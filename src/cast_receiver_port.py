"""GTK-free ``ReceiverPort`` over the existing cast engine (#2007 step 3, #1232).

``CastReceiverPort`` binds one Cast receiver (``host:port``) and drives it with
the same pieces the desktop uses: ``PyChromecastBackend`` for the CASTV2
connection and commands, ``streamer.ffprobe`` plus ``streamer.Session`` for the
HLS transcode and the verified LOAD. It adds no second engine: the session
object is the one ``cast_path`` builds. Connection is lazy (first ``load``) so
daemon start never blocks on a receiver. ``view()`` is the status view the
portal reads (host, state, has_info, active).
"""
from __future__ import annotations

import functools
import math
import pathlib
import threading
import time
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import castctl
from cast_connect_retry import CONNECT_FAILED_MARK
from cast_receiver_audio import CastReceiverAudioMixin
from cast_receiver_external import CastReceiverExternalMixin
from cast_receiver_subtitles import CastReceiverSubtitlesMixin, captions_suspected
from cast_receiver_youtube import CastReceiverYouTubeMixin
import config_defaults
import error_log
import frozen_runtime
import growing_http
import headless_pace
import headless_position
import reliability_metrics
import session_meter
import low_end_policy
import native_youtube
import paths
import media_probe_slots
import media_worker_reservation
import playback_state
import streamer
import withdrawn_stop
import settings
from pychromecast_backend import PyChromecastBackend

DEFAULT_APP = "CC1AD845"  # the default media receiver
LOAD_SETTLE_TIMEOUT = 60.0  # longest a transport command waits for an accepted play's LOAD
# #5502: the room owner runs one command at a time and its HTTP caller gives up after 4 s.
# A receiver that has not acknowledged by then is reported as refused, so the next command
# is not left waiting behind a call nobody is listening to any more.
TRANSPORT_TIMEOUT = 3.0
ATTACH_RETRY = 30.0  # back-off after a failed passive attach for external observation


# In-stream seeks stay this far inside the retained HLS window: FFmpeg may delete the
# oldest segments while the receiver fetches them, and the receiver needs whole
# segments ahead of the target to resume without buffering.
SEEK_WINDOW_MARGIN = 2 * streamer.HLS_SEGMENT_SECONDS
_SCOPED_PORT_LOCK = threading.Lock()
# Containers that store no length: ffprobe estimates it from the bitrate or timestamps.
_ESTIMATED_LENGTH = frozenset({".aac", ".ac3", ".mp3", ".mpg", ".mpeg", ".vob", ".ts", ".m2ts", ".mts"})
_scoped_port_created = False


def hls_window_contains(encoded: float, stream: float, *, finished: bool = False) -> bool:
    """Whether stream second ``stream`` is safely inside the retained window that ends at
    ``encoded`` stream seconds (FFmpeg's ``out_time``). A finished encode deletes nothing
    more and its tail is complete, so only the segments already deleted are out of reach."""
    if (type(finished) is not bool
            or type(encoded) not in (int, float) or type(stream) not in (int, float)):
        return False
    try:
        if not math.isfinite(encoded) or not math.isfinite(stream) or encoded <= 0 or stream < 0:
            return False
    except OverflowError:
        return False
    retained = streamer.HLS_SEGMENT_SECONDS * streamer.HLS_PLAYLIST_SEGMENTS
    oldest = max(0.0, encoded - retained)
    if finished:
        return oldest <= stream <= encoded
    low = oldest + SEEK_WINDOW_MARGIN if oldest > 0 else 0.0
    return low <= stream <= encoded - SEEK_WINDOW_MARGIN


def _log_load_unreachable(port: CastReceiverPort) -> None:
    """A LOAD that failed for want of a connection, not because the receiver rejected it."""
    port.load_unreachable = True  # the owner words the room page's message from this (#9047)
    error_log.log("Headless receiver unreachable during load", exc_info=True,
                  code="cast.load_unreachable")


def _log_load_failure(cancel) -> None:
    """A probe or start that raised. A superseded or stopped LOAD is a cancel, not a fault."""
    if cancel is not None and cancel.is_set():
        error_log.log("Headless receiver load cancelled")
    else:
        error_log.log("Headless receiver load failed", exc_info=True, code="cast.backend_failure")


def _is_connection_failure(exc: BaseException) -> bool:
    """No status at all, or the helper never connected. A refusal is neither."""
    code = getattr(exc, "code", None)
    return code == "cast.receiver_offline" or (
        code == "cast.command_failed" and CONNECT_FAILED_MARK in str(exc))


class CastReceiverPort(CastReceiverAudioMixin, CastReceiverExternalMixin, CastReceiverSubtitlesMixin,
                       CastReceiverYouTubeMixin):
    SERVER_FILMS = True  # a film on the home's media server reaches it as one that another computer holds
    # The mixins read these through the module so a patched module value still applies.
    def _settle_timeout(self) -> float: return LOAD_SETTLE_TIMEOUT  # noqa: E704
    def _transport_timeout(self) -> float: return TRANSPORT_TIMEOUT  # noqa: E704
    def _attach_retry(self) -> float: return ATTACH_RETRY  # noqa: E704

    EXTERNAL_READ_IS_CACHED = True  # castctl.info on the pychromecast backend reads its push cache
    # Every LOAD is a streamer transcode, and the streamer follows an upload that is still
    # arriving, so a guest's film can start before its last byte lands (#5510).
    GROWING_INPUTS = True
    NATIVE_YOUTUBE = True  # native app request, separately confirmed per video

    def __init__(self, address: str, *, cfg: dict | None = None,
                 backend_factory: Callable[[Callable], Any] | None = None,
                 session_factory: Callable[[], Any] = streamer.Session,
                 reservation: media_worker_reservation.Reservation | None = None) -> None:
        host, _, port = address.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError("receiver must be host:port")
        self._reservation = reservation
        self.host, self.port = host, int(port)
        self._claim_worker_slot()
        self.name = f"{host}:{port}"
        self._cfg = dict(config_defaults.DEFAULTS if cfg is None else cfg)
        self._audio_settings = None
        self._hls_identity: Callable[[str], bool] | None = None
        self._session_factory = session_factory
        self._backend_factory = backend_factory
        self._backend: Any = None
        self._device = ""
        self._cast: Any = None
        self._routing_bound = False
        self._passive = False  # attached for observation only: never installed process-wide routing
        self._attach_retry_at = 0.0  # passive observation backs off after a failed connect
        self._session: Any = None
        self._retired: tuple[Any, str] | None = None  # replaced stream the TV may still play
        self._load_superseded = False  # the owner refused this LOAD's URL: a newer one has the TV
        self.own_url = ""  # the stream last offered to the TV: while it shows this, it is ours
        self._load_offered = False  # this attempt's URL reached the LOAD step; the watch holds it
        self._mesh_source = None  # exact source owned by the active LOAD
        self._mesh_resolver = None  # trusted worker-side admission, never a browser URL
        self._mesh_cache_ready = None  # exact verified cache, not arbitrary path existence
        self._loaded_media: streamer.MediaInfo | None = None
        self._youtube_item: str | None = None
        self._youtube_session: tuple[str, str, str] | None = None
        self._native_unconfirmed = False
        self._youtube_captions = False
        self.clock = headless_position.StreamClock()  # source position of the current stream
        self._meter = session_meter.SessionMeter()  # output levels of that stream, for the page
        self.load_unreachable = False  # the latest LOAD never reached the TV
        self.load_refusal = ""  # why its film could not be opened, in words for the room (#9319)
        self._lock = threading.RLock()
        self._loaded = threading.Event()  # clear while an accepted play is still loading
        self._loaded.set()
        self._load_cancel = threading.Event()
        self._cancelled_load_stopped = False
        self._offered: list[tuple[Any, str]] = []  # LOADs sent or about to be, not yet confirmed
        self._late = withdrawn_stop.LateWatch()
        self.stop_cutoff: Callable[[], float | None] = lambda: None  # the owner's, for withdrawn_stop
        self.stop_unconfirmed: Callable[[], None] = lambda: None  # the owner's, for a late refusal
        self._audio: dict = {"volume": None, "muted": None}  # last acknowledged or observed
        self.pace = headless_pace.PaceWatch()  # #5549: an encode slower than playback
        self.on_encoder_death: Callable[[str], None] | None = None  # the owner's (#8904)
        self.on_media_end: Callable[[str], None] | None = None  # the owner's (#9947)
        self.on_tv_seek: Callable[[str, float], None] | None = None  # (media, second) (#10670)
        self._sought: object = None  # the stream whose far seek was reported
        self._far: tuple[float, float] | None = None  # (when, second) first seen outside the window
        self.on_source_lost: Callable[[str, str], None] | None = None  # (media, sentence) (#9319)
        self._metrics_clock: Callable[[], float] = time.monotonic
        self._metrics: reliability_metrics.SessionMetrics | None = None  # the loaded stream's record

    def _claim_worker_slot(self) -> None:
        """Exactly one real port in a scoped engine; no legacy shared fallback."""
        global _scoped_port_created
        worker = paths.media_worker_id()
        if worker is None and self._reservation is None and streamer._MEDIA_WORKER is None:
            return
        claim = self._reservation
        if (claim is None or worker is None or streamer._MEDIA_WORKER != worker
                or streamer.ROOT != paths.hls_cache_dir() or claim.receipt.worker != worker
                or not claim.is_current()):
            raise PermissionError("real worker requires its exact current reservation and HLS namespace")
        with _SCOPED_PORT_LOCK:
            if _scoped_port_created:
                raise PermissionError("real worker already owns a receiver port")
            _scoped_port_created = True

    def _require_reserved_target(self) -> None:
        claim = self._reservation
        if claim is None:
            return
        if (paths.media_worker_id() != claim.receipt.worker
                or streamer._MEDIA_WORKER != claim.receipt.worker
                or streamer.ROOT != paths.hls_cache_dir() or not claim.is_current()):
            raise PermissionError("receiver reservation changed")
        from headless_cast_helper import verify_target_uuid
        verify_target_uuid(self.host, claim.receipt.target)

    # -- connection -------------------------------------------------------
    def _attach(self) -> str:
        """Connect and register the receiver without launching any app (#3920): an
        observer must never replace another sender's cast with our receiver app."""
        with self._lock:
            if self._device:
                return self._device
            import pychromecast
            cast = pychromecast.get_chromecast_from_host(
                (self.host, self.port, uuid.uuid5(uuid.NAMESPACE_URL, self.name),
                 "SmoothCast receiver", self.name), tries=1, retry_wait=0.2, timeout=5)

            def discover(*, callback, **_kwargs):
                callback(cast)
                return SimpleNamespace(stop_discovery=lambda: None)

            backend = (self._backend_factory or (lambda d: PyChromecastBackend(discover=d)))(discover)
            try:
                found = backend.scan(timeout=0)
                if not found:
                    raise OSError(f"receiver {self.name} did not answer")
                cast.wait(timeout=5)
            except BaseException:  # noqa: BLE001 - close the failed attach, then re-raise
                # A failed attach (a TV that is off) recurs every ATTACH_RETRY while
                # observing: never leave its connection behind.
                try:
                    backend.close()
                except Exception:  # noqa: BLE001 - cleanup must not mask the failure
                    error_log.log("Failed receiver attach could not close its backend",
                                  exc_info=True, code="cast.backend_failure")
                raise
            self._cast, self._backend, self._device = cast, backend, found[0].name
            self._passive = True
            return self._device

    def _connect(self) -> str:
        """Attach and route status/commands without launching a receiver app.

        Only the prepared media LOAD helper may launch the app. A status
        subscription or failed encoder must never wake a TV via HDMI-CEC.
        """
        with self._lock:
            self._require_reserved_target()
            device = self._attach()
            if not self._routing_bound:
                # Process-wide engine routing follows the receiver we cast to; a passive
                # observer (another discovered receiver, #3920) never takes it.
                castctl.set_backend(self._backend)
                target = (["--sc-target-uuid", self._reservation.receipt.target]
                          if self._reservation is not None else [])
                castctl.set_cast_helper(lambda args: frozen_runtime.cast_helper_command(
                    pathlib.Path(__file__).with_name("headless_cast_helper.py"),
                    [self.name, *target, *args]))
                self._passive = False
                self._routing_bound = True
            return device

    # -- ReceiverPort -------------------------------------------------------
    def begin_load(self) -> None:
        """The owner accepted a play whose LOAD runs on a worker: hold transport commands
        until it settles, so an immediate pause is ordered after the LOAD, not refused."""
        self._load_cancel.clear()
        self._youtube_buffering = None
        self._cancelled_load_stopped = False
        self._loaded.clear()

    def cancel_load(self) -> None:
        """Signal the current preparation without blocking the owner."""
        self._load_cancel.set()

    def wait_loaded(self, timeout: float = LOAD_SETTLE_TIMEOUT) -> bool:
        """Block until a pending LOAD settles (bounded). The owner calls this *before*
        taking its lock, so one slow LOAD does not serialise every other command (#3343)."""
        return self._loaded.wait(timeout)

    def load(self, media: str, start: float = 0.0) -> bool:
        """Start ``media`` at source second ``start`` (the desktop's transcode ``-ss``)."""
        return self._load_entry(media, start)

    def load_recovery(self, media: str, start: float, guard: dict) -> bool:
        """Trusted, explicitly guarded LOAD; never falls back to a normal cast."""
        return self._load_entry(media, start, guarded=True, guard=guard)

    def _load_entry(self, media, start, *, guarded=False, guard=None) -> bool:
        source = None
        attempt = None
        accepted = self.load_unreachable = self._load_superseded = False
        self.load_refusal = ""
        try:
            if self._reservation is not None and (guarded or native_youtube.video_id(media) is not None):
                return False  # these paths need separate scoped-worker qualification
            if guarded:
                from headless_cast_helper import _guard_identity
                session, media_session, content = _guard_identity(guard)
                guard = {"receiver_session_id": session, "media_session_id": media_session,
                         "content_id": content}
                if native_youtube.video_id(media) is not None:
                    return False
            # Include source admission, probe and connection in the startup
            # measurement. Native YouTube has a separate LOAD contract.
            if native_youtube.video_id(media) is None:
                attempt = reliability_metrics.SessionMetrics("cast", started=self._metrics_clock())
            if self._mesh_resolver is not None and attempt is not None:
                if not self._loaded.is_set() and self._load_cancel.is_set():
                    return False
                try:
                    candidate = self._mesh_resolver(media)
                except streamer.StreamPreparationError as exc:
                    self.load_refusal = str(exc)  # the TV was never asked
                    raise
                if candidate is not None:
                    if getattr(candidate, "is_mesh_source", False) is not True:
                        return False
                    with self._lock:
                        if candidate is self._mesh_source:
                            return False  # a replacement must own a fresh generation
                    source = candidate
                    if start <= 0 and getattr(self._loaded_media, "path", None) != pathlib.Path(media):
                        start = getattr(candidate, "resume_at", 0.0)    # a fresh play, not a jump back to the start
            if attempt is None:
                accepted = self._load(media, start)
                return accepted
            recovery_kw = {"recovery_guard": guard} if guarded else {}
            accepted = self._load(media, start, mesh_source=source, attempt=attempt, **recovery_kw)
            return accepted
        except Exception:  # noqa: BLE001 - admission failure is a refused LOAD
            error_log.log("Receiver source admission failed", exc_info=True, code="cast.backend_failure")
            return False
        finally:
            interrupted = not self._loaded.is_set() and self._load_cancel.is_set()
            if not (accepted or interrupted or self._load_superseded):
                self._stop_retired()
            with self._lock:
                adopted = source is not None and source is self._mesh_source
            if source is not None and not adopted:
                self._close_mesh_source(source)
            if attempt is not None and not accepted:
                with self._lock:
                    active_attempt = self._metrics is attempt
                # A refused preparation must not finish the previous stream's
                # record, or count an already adopted attempt a second time.
                if not active_attempt:
                    self._finish_metrics(attempt, "interrupted" if interrupted else "failed")
            self._loaded.set()

    def bind_mesh_source(self, resolver) -> None:
        """Install a trusted resolver of admitted media identities to fresh mesh sources.

        None retains the existing local-file path. Resolution runs on the LOAD worker.
        """
        self._mesh_resolver = resolver
        self._mesh_cache_ready = None  # a new resolver must explicitly supply its verifier

    def bind_mesh_cache(self, verifier) -> None:
        """Bind the trusted cache verifier used only before receiver LOAD."""
        self._mesh_cache_ready = verifier

    def _probe_mesh_or_cache(self, source, media: str, cancel, cancel_kw):
        from growing_file import Cancelled, Stalled, Superseded

        try:
            info = streamer.ffprobe_mesh(source, pathlib.Path(media).name, **cancel_kw)
        except (streamer.StreamError, OSError, Cancelled, Stalled, Superseded):
            # Never replay a LOAD. This fallback runs before connect, encoder
            # startup or retirement of the existing receiver stream.
            if ((cancel is not None and cancel.is_set())
                    or self._mesh_cache_ready is None
                    or not self._mesh_cache_ready(media)
                    or (cancel is not None and cancel.is_set())):
                raise
            self._close_mesh_source(source)
            return streamer.ffprobe(pathlib.Path(media), **cancel_kw), None
        # Session and room state retain the exact queue identity.
        info.path = pathlib.Path(media)
        return info, source

    @staticmethod
    def _close_mesh_source(source) -> None:
        if source is not None:
            try:
                source.close()
            except Exception:  # noqa: BLE001 - never strand receiver cleanup
                error_log.log("Mesh decoder source cleanup failed", exc_info=True,
                              code="cast.backend_cleanup_failed")

    def bind_hls_identity(self, observer: Callable[[str], bool] | None) -> None:
        """Supply the current owner generation's pre-LOAD identity observer."""
        self._hls_identity = observer

    def _observe_hls(self, observer: Callable[[str], bool] | None, url: str) -> bool:
        self._load_offered = True
        self.own_url = url
        accepted = observer is None or observer(url)
        self._load_superseded = not accepted
        if accepted:
            self._late.cancel()  # about to be sent: no late STOP may follow into it
        return accepted

    def _stop_retired(self) -> None:
        """A failed LOAD left no session: STOP the replaced stream (#3251), only if the
        TV still reports that exact URL."""
        if self._session is not None or self._retired is None:
            return
        session, url = self._retired
        try:
            self._require_reserved_target()
        except Exception:  # noqa: BLE001 - unknown target identity never authorises transport
            return
        if session.stop_owned_hls(self._device, url):
            self._retired = None

    def bind_audio_settings(self, provider):
        """Read host-owned audio settings on each new encoder, not on every meter tick."""
        self._audio_settings = provider

    def _load(self, media: str, start: float, *, mesh_source=None, attempt=None,
              recovery_guard=None) -> bool:
        # The owner arms cancellation before handing the LOAD to the worker.
        # Standalone synchronous callers retain the original probe contract.
        cancel = self._load_cancel if not self._loaded.is_set() else None
        cancel_kw = {"cancel": cancel} if cancel is not None else {}
        if cancel is not None and cancel.is_set():
            return False
        video = native_youtube.video_id(media)
        if video is not None:
            return self._load_youtube(media, video, start, cancel)
        try:
            live: dict[str, object] = self._audio_settings() if self._audio_settings is not None else {}
            cfg = {**self._cfg, **live}
            audio = settings.AudioSettings.from_config(cfg)
            if mesh_source is None:
                info = streamer.ffprobe(pathlib.Path(media), **cancel_kw)
            else:
                info, mesh_source = self._probe_mesh_or_cache(mesh_source, media, cancel, cancel_kw)
            if cancel is not None and cancel.is_set():
                return False  # preserve any previous stream for ordered shutdown
        except Exception as exc:  # noqa: BLE001 - any engine failure is a refused LOAD, never a daemon crash
            self.load_refusal = media_probe_slots.refusal_words(exc)  # the TV was never asked
            _log_load_failure(cancel)
            return False
        try:
            device = self._connect()
            if cancel is not None and cancel.is_set():
                return False
        except PermissionError:  # the reservation or target identity, not the network
            error_log.log("Headless receiver load failed", exc_info=True, code="cast.backend_failure")
            return False
        except Exception:  # noqa: BLE001 - never a daemon crash
            _log_load_unreachable(self)
            return False
        # Retire the previous stream *before* starting the next, as cast_session does:
        # Session.stop clears shared HLS state (server, segments, playlist, session
        # record), so stopping it after the new start reset the new stream (#3369).
        if attempt is None:
            attempt = reliability_metrics.SessionMetrics("cast", started=self._metrics_clock())
        with self._lock:
            previous, self._session = self._session, None
            previous_source, self._mesh_source = self._mesh_source, None
            replaced, self._metrics = self._metrics, None
            self._loaded_media = None
            if self._youtube_session is not None:  # a refused LOAD leaves it playing: end_youtube needs it
                self._left_youtube, self._left_for_file = self._youtube_session, True
            self._youtube_item = self._youtube_session = None
            self._native_unconfirmed = False
            self._youtube_buffering = None
            self.clock.clear()
        self._finish_metrics(replaced, "replaced")
        # Read before stop() clears it. A cancelled LOAD leaves it for the next one.
        state: Any = getattr(previous, "state", None)
        url = getattr(state, "stream_url", "")
        if url and state.mode == "transcode" and state.device == device:
            self._retired = (previous, url)
        try:
            if previous is not None:
                self._stop_session(previous, send_stop=False)
        finally:
            self._close_mesh_source(previous_source)
        if cancel is not None and cancel.is_set():
            return False
        session = None
        retry = self._load_offered = False
        self._subtitle_loaded = None  # only this LOAD's captions may be blamed for its failure
        try:
            session = self._session_factory()
            if recovery_guard is not None:
                from headless_cast_helper import recovery_command
                session._receiver_load_command = recovery_command(self.name, device, recovery_guard)
            # A length ffprobe only estimates would promise segments that never come.
            session.full_length = (recovery_guard is None
                                   and pathlib.Path(media).suffix.lower() not in _ESTIMATED_LENGTH)
            session.on_receiver_load = functools.partial(self._observe_hls, self._hls_identity)
            if cancel is not None:
                withdrawn_stop.track(session, self._offered)
            if self.on_encoder_death is not None:
                session.on_encoder_death = functools.partial(self.on_encoder_death, media)
            if mesh_source is not None and self.on_source_lost is not None:
                mesh_source.on_lost = functools.partial(self.on_source_lost, media)
            quality = self.pace.quality(media, low_end_policy.starting_quality(cfg, info))  # lighter once stepped down
            self._remember_sound(media, info, cfg)
            session.start_transcode(
                info, start, device=device, quality=quality, audio_profile=cfg["audio"],
                **self._subtitle_args(media, info, cfg),
                title=str(getattr(info, "title", "") or getattr(mesh_source, "title", "")).strip() or pathlib.Path(media).stem,
                device_ip=self.host, audio_gain_db=audio.gain, audio_loudness=audio.loudness,
                music_autogain=audio.music_autogain, master_strip=audio, **cancel_kw)
        except Exception as exc:  # noqa: BLE001 - any engine failure is a refused LOAD, never a daemon crash
            if _is_connection_failure(exc) and not (cancel is not None and cancel.is_set()):
                _log_load_unreachable(self)
            else:
                _log_load_failure(cancel)
                # Never a second URL once one was offered: the watch binds one per LOAD.
                # Nor are captions to blame when the film's own source went away: it clears on_lost to say so.
                lost = mesh_source is not None and self.on_source_lost is not None and mesh_source.on_lost is None
                retry = (not self._load_offered and recovery_guard is None and not lost and captions_suspected(exc)
                         and not (cancel is not None and cancel.is_set()))
            # Startup may have created an encoder, HLS server or helper before
            # raising. Retire that candidate while this LOAD still owns cleanup;
            # no remote STOP when the receiver's ownership is uncertain.
            if session is not None:
                if cancel is not None and cancel.is_set():
                    self._cancelled_load_stopped = (
                        getattr(session, "cancelled_load_stopped", False) is True)
                self._stop_session(session, send_stop=False)
            if retry:  # same position, no captions; the choice is then off, so only once
                return self._load_without_captions(media, cancel, functools.partial(
                    self._load, media, start, mesh_source=mesh_source, attempt=attempt))
            return False  # the LOAD entry point records the failed attempt
        state = getattr(session, "state", None)
        offset, speed = getattr(state, "offset", None), getattr(state, "speed", None)
        duration = getattr(info, "duration", None)
        attempt.mode = "transcode"
        attempt.encoder = "software" if getattr(session, "used_software_fallback", False) is True else "hardware"
        path = getattr(info, "path", None)
        if getattr(info, "browser_source", None) is not None:
            self._meter.start_output(session)  # never a second pull through the relay
        elif isinstance(path, pathlib.Path) and path.is_absolute():
            # An arriving upload is read through the same loopback URL as its encoder.
            self._meter.start(growing_http.input_for(path), session)  # before publication, so any retire stops it
        with self._lock:
            self._session, self._retired = session, None
            self._left_youtube = None
            self._offered.clear()
            self._mesh_source = mesh_source
            self._metrics = attempt
            self._loaded_media = info
            self.clock.start(offset if isinstance(offset, (int, float)) else start,
                             duration if isinstance(duration, (int, float)) else 0.0,
                             speed if isinstance(speed, (int, float)) else 1.0,
                             confirmed=False,
                             origin=0.0 if getattr(session, "timeline", None) is not None else None)
            # The watch can deliver the first matching event before the LOAD
            # worker installs its clock. Seed it from the actual readiness sample.
            ready = getattr(session, "receiver_ready_info", None)
            if isinstance(ready, dict):
                self.clock.observe(ready, True)
        self.pace.start(session, media, info, quality)
        return True

    def _finish_metrics(self, metrics, outcome: str) -> None:
        """Write one privacy-safe session record (#5601); a failed write never matters."""
        if metrics is None:
            return
        try:
            reliability_metrics.append(metrics.finish(outcome, now=self._metrics_clock()))
        except Exception:  # noqa: BLE001 - telemetry must never break playback
            error_log.log_throttled("Headless session record failed", "Headless session record could not be written",
                                    code="cast.backend_failure")

    def _command(self, *args: str) -> bool:
        # A timeout is not permission to send to an unsettled receiver.
        if not self._loaded.wait(LOAD_SETTLE_TIMEOUT) or not self._device:
            return False
        try:
            self._require_reserved_target()
        except Exception:  # noqa: BLE001 - unknown target identity never authorises transport
            return False
        if self._native_unconfirmed and args[0] in {"play", "pause", "seek", "stop"}:
            return False
        if self._youtube_session is not None and args[0] in {"play", "pause", "seek", "stop"}:
            info = self._own_backend("info")(self._device, timeout=2)
            if native_youtube.session(info) != self._youtube_session:
                return False  # never control a replacement video or unrelated app
        if not self._routing_bound and args[0] in {"volume", "volumemute"}:
            # #9539: before the first cast the process-wide route does not know this
            # receiver. Level and mute go to our own connection, taking no routing.
            try:
                return bool(self._own_backend("command")(self._device, *args, timeout=TRANSPORT_TIMEOUT)[0])
            except Exception:  # noqa: BLE001 - a refused command, never a daemon crash
                return False
        return bool(castctl.command(self._device, *args, timeout=TRANSPORT_TIMEOUT)[0])

    def control_external(self, command: str, value: object = None) -> bool:
        # Independent workers own their own stream, never another sender's cast.
        if self._reservation is not None:
            return False
        return super().control_external(command, value)

    def pause(self) -> bool:
        ok = self._command("pause")
        if ok:
            self.clock.transport("PAUSED")
        return ok

    def resume(self) -> bool:
        ok = self._command("play")
        if ok:
            self.clock.transport("PLAYING")
        return ok

    def seek(self, position: float) -> bool:
        """``position`` is source time; the stream's clock began at its offset. Before
        that offset the desktop restarts the transcode at the target, and so do we."""
        stream = self.clock.stream_time(position)
        ok = stream is not None and self._command("seek", str(stream))
        if ok:
            self.clock.transport(self.clock.display()[2], position)
            metrics = self._metrics
            if metrics is not None:
                metrics.forget_position()
        return ok

    def reload_at_seek(self, position: float) -> bool:
        """True when the receiver cannot reach ``position`` inside the current stream.

        A transcode is a sliding live HLS window: FFmpeg keeps the newest
        ``HLS_PLAYLIST_SEGMENTS`` segments and deletes the rest, and it has only
        encoded up to its own progress. A target before the stream's offset, behind
        the retained window or ahead of the encoder is not in the playlist, so the
        transcode restarts there, as the desktop always did. Unknown progress
        restarts too: a guessed window would strand the receiver."""
        if self._youtube_item is not None:
            return False  # native player seeks directly; never restart an encoder
        stream = self.clock.encoder_time(position)
        if stream is None:
            return True
        with self._lock:
            session = self._session
        if getattr(getattr(session, "state", None), "mode", None) != "transcode":
            return False  # a direct cast is one seekable file
        try:
            progress = session.progress()
            encoded, finished = progress.out_time, progress.done
        except Exception:  # noqa: BLE001 - unreadable progress is unknown, never "seekable"
            return True
        return not hls_window_contains(encoded, stream, finished=finished)

    def fresh_buffer_ahead(self, now: float) -> float | None:
        """Read now for ``PlaybackFeed`` (#10113): an unfinished local transcode only."""
        with self._lock:
            session = self._session if self._loaded.is_set() else None
        if getattr(getattr(session, "state", None), "mode", None) != "transcode":
            return None
        progress = session.progress()
        return None if progress.done else self.clock.buffer_ahead(progress.out_time)

    def observe(self, info: dict | None, active: bool) -> None:
        """A status sample of the current stream (from ``receiver_watch``)."""
        self.clock.observe(info, active)
        if active:
            self.follow_tv(info)
            self._follow_youtube(info)
        self._note_audio(info)
        metrics = self._metrics
        if active and metrics is not None:
            report, rate = info or {}, (info or {}).get("playback_rate")
            # Do not carry a normal-speed baseline across another playback rate.
            normal_rate = rate is None or (type(rate) in (int, float) and rate == 1)
            if not normal_rate:
                metrics.forget_position()
            stamp = report.get("status_stamp") if normal_rate else None
            if metrics.observe_state(castctl.player_state(info), now=self._metrics_clock(),
                                     position=report.get("current_time"), stamp=stamp):
                # The time of each stall, to compare with what people in the room saw.
                error_log.log("The TV stopped to buffer during playback "
                              f"(it reported {castctl.player_state(info).lower()}).")

    def follow_tv(self, info: dict | None) -> None:
        """The TV's bar spans the whole film, but only a window of it is encoded. When the
        TV moves (or wakes from a long pause) outside that window, restart there; when it
        waits at the end of a film shorter than its stated length, the film is over.
        Two reports a second apart must agree: a buffering TV can briefly show a wrong place."""
        with self._lock:
            session = self._session if self._loaded.is_set() else None
        state = castctl.player_state(info)
        position = self.clock.reported(info)
        if (getattr(session, "timeline", None) is None or session is self._sought
                or state not in ("PLAYING", "BUFFERING") or position is None):
            return
        media, progress = session.state.file, session.progress()
        encoded, at = progress.out_time, self.clock.encoder_time(position)
        retained = streamer.HLS_SEGMENT_SECONDS * streamer.HLS_PLAYLIST_SEGMENTS
        inside = at is not None and encoded - retained <= at <= encoded + streamer.HLS_SEGMENT_SECONDS
        waiting = inside and state == "BUFFERING" and progress.done and at >= encoded - 1.0
        if not encoded or (inside and not waiting):
            self._far = None
            return
        now, far = time.monotonic(), self._far
        if far is None or abs(far[1] - position) > 3.0 + (now - far[0]) * 2:
            self._far = (now, position)
            return
        if now - far[0] < 1.0:
            return
        if waiting:
            if self.on_media_end is not None:
                self._sought = session
                self.on_media_end(media)
            return
        if self.on_tv_seek is not None:
            self._sought = session
            self.on_tv_seek(media, position)

    def position(self) -> float | None:
        """Last confirmed source second of the current stream, or None."""
        return self.clock.value()

    def recovery_position(self, media: str, evidence) -> float | None:
        """Map pre-settlement receiver evidence only against this exact loaded HLS URL."""
        with self._lock:
            state = getattr(self._session, "state", None)
            if (not self._loaded.is_set() or state is None
                    or getattr(state, "mode", None) != "transcode"
                    or state.file != str(pathlib.Path(media))
                    or getattr(state, "stream_url", None) != evidence.content_id):
                return None
            return playback_state.absolute_encoded_position(
                0.0 if getattr(self._session, "timeline", None) is not None else state.offset, evidence.elapsed, state.duration, speed=state.speed)

    def playback_display(self, media: str):
        """Only expose the matching loaded generation's observational clock."""
        with self._lock:
            if self._loaded.is_set() and self._youtube_item == media:
                return self.clock.display()
            state = getattr(self._session, "state", None)
            if (not self._loaded.is_set() or state is None
                    or state.file != str(pathlib.Path(media))):
                return None
            return self.clock.display()

    def playback_levels(self, media: str) -> dict | None:
        """Measured output levels of the matching loaded stream; no receiver I/O."""
        with self._lock:
            session = self._session if self._loaded.is_set() else None
        if getattr(getattr(session, "state", None), "file", None) != str(pathlib.Path(media)):
            return None
        position, _rate, state = self.clock.display()
        return self._meter.view(session, position, paused=state == "PAUSED")

    def levels_note(self, media: str) -> str | None:
        """Why the matching loaded source cannot be metered; None when it can be."""
        with self._lock:
            if not self._loaded.is_set():
                return None
            youtube, info, session = self._youtube_item, self._loaded_media, self._session
        if youtube == media:
            return session_meter.YOUTUBE_NOTE
        if (getattr(info, "browser_source", None) is not None
                and str(getattr(info, "path", None)) == str(pathlib.Path(media))
                and not self._meter.metering(session)):
            return session_meter.RELAY_NOTE
        return None

    def pace_view(self, media: str) -> dict | None:
        """The loaded stream's encode pace for the room status (cached; no I/O)."""
        with self._lock:
            session = self._session if self._loaded.is_set() else None
        return self.pace.view(session, media)

    def starving(self) -> bool:
        """The receiver never started, is buffering or has nearly played all that is encoded."""
        with self._lock:
            session = self._session if self._loaded.is_set() else None
        progress = getattr(session, "progress", None)
        if not callable(progress):
            return False
        try:
            snapshot = progress()
            encoded = getattr(snapshot, "out_time", None)
            if (getattr(snapshot, "done", False) is True or type(encoded) not in (int, float)
                    or not math.isfinite(encoded) or encoded < 0):
                return False
        except Exception:  # noqa: BLE001 - unavailable lead is not proof of starvation
            return False
        with self._lock:
            return (self._loaded.is_set() and self._session is session
                    and self.clock.starving(encoded))

    def duration(self) -> float | None:
        """Source runtime of the current stream, or None."""
        return self.clock.duration()

    def stopped_short(self, media: str) -> float | None:
        """The source second at which our converter stopped before the end of ``media``, or None.

        A converter that is ended, or that loses its source, can still close the playlist
        properly, so the TV reports an ordinary finish (#8953)."""
        with self._lock:
            session = self._session if self._loaded.is_set() else None
        state = getattr(session, "state", None)
        encoder, progress = getattr(session, "ffmpeg", None), getattr(session, "progress", None)
        code = encoder.poll() if encoder is not None else None
        if (code is None or not callable(progress) or getattr(state, "mode", None) != "transcode"
                or state.file != str(pathlib.Path(media))):
            return None
        return playback_state.stopped_short(
            state.offset, progress().out_time, state.duration, speed=state.speed,
            clean=code == 0, estimated=pathlib.Path(media).suffix.lower() in _ESTIMATED_LENGTH)

    def connect(self) -> str:
        """Connect (once) and return the device name, for status subscription before a LOAD."""
        return self._connect()

    def retire(self) -> None:
        """Retire the local stream after the receiver reported the item over (finished,
        failed, gone). Sends nothing to the receiver: after a confirmed IDLE another app
        may already be playing, so the desktop never stops then either."""
        with self._lock:
            session, self._session = self._session, None
            source, self._mesh_source = self._mesh_source, None
            metrics, self._metrics = self._metrics, None
            self._loaded_media = None
            self._youtube_item = self._youtube_session = None
            self.clock.clear()
        self._finish_metrics(metrics, "completed")
        try:
            if session is not None:
                self._stop_session(session, send_stop=False)
        finally:
            self._close_mesh_source(source)

    def stop(self) -> bool:
        if not self.wait_loaded():
            return False  # never clear a session while its LOAD is still preparing
        try:
            self._require_reserved_target()
        except Exception:  # noqa: BLE001 - do not stop an unidentified replacement receiver
            return False
        if self._native_unconfirmed:
            return False  # no acknowledged ownership, never send a blind STOP
        if self._youtube_session is not None:
            ok = self._command("stop")
            if ok:
                self.retire()
            return ok
        with self._lock:
            session, self._session = self._session, None
            source, self._mesh_source = self._mesh_source, None
            metrics, self._metrics = self._metrics, None
            self._loaded_media = None
            self.clock.clear()
        self._finish_metrics(metrics, "stopped")
        try:
            if session is not None:
                # Session.stop already sends STOP and returns its actual verdict.
                # Never issue a second STOP after the receiver may have changed apps.
                return self._stop_session(session, send_stop=True)
        finally:
            self._close_mesh_source(source)
        if self._load_cancel.is_set():
            # A cancelled LOAD may have reached the receiver before its
            # confirmation failed. The engine attempts exact-URL cleanup.
            # Reuse only the actual owned STOP acknowledgement from this
            # cancelled generation, else watch for our exact URLs: the TV
            # keeps playing the old one until the new one lands. Never blind.
            accepted = self._cancelled_load_stopped
            self._cancelled_load_stopped = False
            offered, self._offered = self._offered, []
            return accepted or withdrawn_stop.stop(self._device, self._retired, offered, self.stop_cutoff,
                                                  self._late, self._require_reserved_target,
                                                  self.stop_unconfirmed)
        return self._command("stop")

    def _stop_session(self, session, *, send_stop: bool) -> bool:
        self.pace.stop(session)
        self._meter.stop(session)
        try:
            return bool(session.stop(self._device, send_stop=send_stop))
        except Exception:  # noqa: BLE001 - cleanup must not mask the operation result
            error_log.log("Headless receiver session stop failed", exc_info=True, code="cast.backend_failure")
            return False

    # -- status view ----------------------------------------------------------
    def preview_media(self, media: str) -> streamer.MediaInfo | None:
        """Read the verified loaded file, not a browser path or receiver URL."""
        with self._lock:
            info = self._loaded_media
            session = self._session
            state = getattr(session, "state", None)
            if (not self._loaded.is_set() or info is None or state is None
                    or not isinstance(getattr(info, "path", None), pathlib.Path) or not info.path.is_absolute()
                    or str(info.path) != str(pathlib.Path(media))
                    or getattr(state, "file", None) != str(info.path)
                    or getattr(info, "browser_source", None) is not None
                    or getattr(session, "_growing_input_path", None) is not None):
                return None
            return info

    def duration_for(self, media: str) -> float:
        """Duration of the matching loaded source, without querying the receiver."""
        if self._youtube_item == media and self._loaded.is_set():
            return self.clock.duration() or 0.0
        state = getattr(self._session, "state", None)
        return state.duration if state is not None and state.file == str(pathlib.Path(media)) else 0.0

    def view(self) -> dict:
        """Host, state, has_info and active, as ``portal_host_ops.upload_target`` reads them."""
        info = None
        if self._device:
            try:
                info = self._own_backend("info")(self._device, timeout=2)
            except Exception:  # noqa: BLE001 - a status probe must not raise into the portal
                info = None
        state = castctl.player_state(info) if info else ("OFFLINE" if not self._device else "UNKNOWN")
        return {"host": self.host, "state": state, "has_info": info is not None,
                "active": bool(info) and castctl.is_playing(info)}

    def close_idle(self) -> None:
        """Release an idle target without STOPping another sender's media."""
        self._late.cancel()
        self.retire()
        backend, self._backend = self._backend, None
        if backend is not None:
            if not self._passive:  # a passive observer never installed the process-wide helper
                castctl.set_cast_helper(None)
            backend.close()

    def close(self) -> None:
        self.stop()
        self.close_subtitles()
        self.close_idle()
