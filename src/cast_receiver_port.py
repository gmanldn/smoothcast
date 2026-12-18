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

import math
import pathlib
import sys
import threading
import time
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import castctl
import config_defaults
import error_log
import headless_pace
import headless_position
import reliability_metrics
import low_end_policy
import native_youtube
import streamer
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


def hls_window_contains(encoded: float, stream: float, *, finished: bool = False) -> bool:
    """Whether stream second ``stream`` is safely inside the retained window that ends at
    ``encoded`` stream seconds (FFmpeg's ``out_time``). A finished encode deletes nothing
    more and its tail is complete, so only the segments already deleted are out of reach."""
    retained = streamer.HLS_SEGMENT_SECONDS * streamer.HLS_PLAYLIST_SEGMENTS
    oldest = max(0.0, encoded - retained)
    if finished:
        return oldest <= stream <= encoded
    low = oldest + SEEK_WINDOW_MARGIN if oldest > 0 else 0.0
    return low <= stream <= encoded - SEEK_WINDOW_MARGIN


class CastReceiverPort:
    EXTERNAL_READ_IS_CACHED = True  # castctl.info on the pychromecast backend reads its push cache
    # Every LOAD is a streamer transcode, and the streamer follows an upload that is still
    # arriving, so a guest's film can start before its last byte lands (#5510).
    GROWING_INPUTS = True
    NATIVE_YOUTUBE = True  # native app request, separately confirmed per video

    def __init__(self, address: str, *, cfg: dict | None = None,
                 backend_factory: Callable[[Callable], Any] | None = None,
                 session_factory: Callable[[], Any] = streamer.Session) -> None:
        host, _, port = address.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError("receiver must be host:port")
        self.host, self.port = host, int(port)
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
        self._mesh_source = None  # exact source owned by the active LOAD
        self._mesh_resolver = None  # trusted worker-side admission, never a browser URL
        self._loaded_media: streamer.MediaInfo | None = None
        self._youtube_item: str | None = None
        self._youtube_session: tuple[str, str, str] | None = None
        self._native_unconfirmed = False
        self.clock = headless_position.StreamClock()  # source position of the current stream
        self._lock = threading.RLock()
        self._loaded = threading.Event()  # clear while an accepted play is still loading
        self._loaded.set()
        self._load_cancel = threading.Event()
        self._cancelled_load_stopped = False
        self._audio: dict = {"volume": None, "muted": None}  # last acknowledged or observed
        self.pace = headless_pace.PaceWatch()  # #5549: an encode slower than playback
        self._metrics_clock: Callable[[], float] = time.monotonic
        self._metrics: reliability_metrics.SessionMetrics | None = None  # the loaded stream's record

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
            device = self._attach()
            if not self._routing_bound:
                # Process-wide engine routing follows the receiver we cast to; a passive
                # observer (another discovered receiver, #3920) never takes it.
                castctl.set_backend(self._backend)
                castctl.set_cast_helper(lambda args: [
                    sys.executable, str(pathlib.Path(__file__).with_name("headless_cast_helper.py")),
                    self.name, *args])
                self._passive = False
                self._routing_bound = True
            return device

    # -- ReceiverPort -------------------------------------------------------
    def begin_load(self) -> None:
        """The owner accepted a play whose LOAD runs on a worker: hold transport commands
        until it settles, so an immediate pause is ordered after the LOAD, not refused."""
        self._load_cancel.clear()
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
        source = None
        try:
            if self._mesh_resolver is not None and native_youtube.video_id(media) is None:
                if not self._loaded.is_set() and self._load_cancel.is_set():
                    return False
                from mesh_playback_source import MeshPlaybackSource
                candidate = self._mesh_resolver(media)
                if candidate is not None:
                    if not isinstance(candidate, MeshPlaybackSource):
                        return False
                    with self._lock:
                        if candidate is self._mesh_source:
                            return False  # a replacement must own a fresh generation
                    source = candidate
            if source is None:
                return self._load(media, start)
            return self._load(media, start, mesh_source=source)
        except Exception:  # noqa: BLE001 - admission failure is a refused LOAD
            error_log.log("Receiver source admission failed", exc_info=True, code="cast.backend_failure")
            return False
        finally:
            with self._lock:
                adopted = source is not None and source is self._mesh_source
            if source is not None and not adopted:
                self._close_mesh_source(source)
            self._loaded.set()

    def bind_mesh_source(self, resolver) -> None:
        """Install a trusted resolver of admitted media identities to fresh mesh sources.

        None retains the existing local-file path. Resolution runs on the LOAD worker.
        """
        self._mesh_resolver = resolver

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

    def bind_audio_settings(self, provider):
        """Read host-owned audio settings on each new encoder, not on every meter tick."""
        self._audio_settings = provider

    def _load(self, media: str, start: float, *, mesh_source=None) -> bool:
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
                info = streamer.ffprobe_mesh(mesh_source, pathlib.Path(media).name, **cancel_kw)
                # Session state and room status must refer to the exact queue item,
                # not to a transient loopback URL or its basename.
                info.path = pathlib.Path(media)
            if cancel is not None and cancel.is_set():
                return False  # preserve any previous stream for ordered shutdown
            device = self._connect()
            if cancel is not None and cancel.is_set():
                return False
        except Exception:  # noqa: BLE001 - any engine failure is a refused LOAD, never a daemon crash
            error_log.log("Headless receiver load failed", exc_info=True, code="cast.backend_failure")
            return False
        # Retire the previous stream *before* starting the next, as cast_session does:
        # Session.stop clears shared HLS state (server, segments, playlist, session
        # record), so stopping it after the new start reset the new stream (#3369).
        attempt = reliability_metrics.SessionMetrics("cast", started=self._metrics_clock())
        with self._lock:
            previous, self._session = self._session, None
            previous_source, self._mesh_source = self._mesh_source, None
            replaced, self._metrics = self._metrics, None
            self._loaded_media = None
            self._youtube_item = self._youtube_session = None
            self._native_unconfirmed = False
            self.clock.clear()
        self._finish_metrics(replaced, "replaced")
        try:
            if previous is not None:
                self._stop_session(previous, send_stop=False)
        finally:
            self._close_mesh_source(previous_source)
        if cancel is not None and cancel.is_set():
            return False
        session = None
        try:
            session = self._session_factory()
            if self._hls_identity is not None:
                session.on_receiver_load = self._hls_identity
            quality = self.pace.quality(media, low_end_policy.starting_quality(cfg, info))  # lighter once stepped down
            session.start_transcode(
                info, start, device=device, quality=quality, audio_profile=cfg["audio"],
                subs_file=None, burn_subs=False,
                title=str(getattr(info, "title", "") or "").strip() or pathlib.Path(media).stem,
                device_ip=self.host, audio_gain_db=audio.gain, audio_loudness=audio.loudness,
                music_autogain=audio.music_autogain, master_strip=audio, **cancel_kw)
        except Exception:  # noqa: BLE001 - any engine failure is a refused LOAD, never a daemon crash
            error_log.log("Headless receiver load failed", exc_info=True, code="cast.backend_failure")
            # Startup may have created an encoder, HLS server or helper before
            # raising. Retire that candidate while this LOAD still owns cleanup;
            # no remote STOP when the receiver's ownership is uncertain.
            if session is not None:
                if cancel is not None and cancel.is_set():
                    self._cancelled_load_stopped = (
                        getattr(session, "cancelled_load_stopped", False) is True)
                self._stop_session(session, send_stop=False)
            self._finish_metrics(attempt, "failed")
            return False
        state = getattr(session, "state", None)
        offset, speed = getattr(state, "offset", None), getattr(state, "speed", None)
        duration = getattr(info, "duration", None)
        attempt.mode = "transcode"
        attempt.encoder = "software" if getattr(session, "used_software_fallback", False) is True else "hardware"
        with self._lock:
            self._session = session
            self._mesh_source = mesh_source
            self._metrics = attempt
            self._loaded_media = info
            self.clock.start(offset if isinstance(offset, (int, float)) else start,
                             duration if isinstance(duration, (int, float)) else 0.0,
                             speed if isinstance(speed, (int, float)) else 1.0)
        self.pace.start(session, media, info, quality)
        return True

    def _load_youtube(self, media: str, video: str, start: float, cancel) -> bool:
        # Do not feed provider identities to ffprobe/FFmpeg. The native YouTube
        # application handles playback, availability, authentication and adverts.
        try:
            device = self._connect()
            if cancel is not None and cancel.is_set():
                return False
            self.retire()  # retire the local HLS generation; never STOP another app
            self._native_unconfirmed = True

            def read():
                return self._own_backend("info")(device, timeout=2)

            info = native_youtube.launch(self._cast, video, read, cancel)
            if info is None or (cancel is not None and cancel.is_set()):
                return False
            identity = native_youtube.session(info)
            if identity is None or identity[0] != video:
                return False
            if start > 0:
                # Resume is an explicit receiver seek, not an FFmpeg offset.
                if native_youtube.session(read()) != identity:
                    return False
                if not castctl.command(device, "seek", str(start), timeout=TRANSPORT_TIMEOUT)[0]:
                    return False
            duration = info.get("duration")
            runtime = float(duration) if type(duration) in (int, float) and math.isfinite(duration) else 0.0
            with self._lock:
                self._youtube_item, self._youtube_session = media, identity
                self._native_unconfirmed = False
                self.clock.start(0.0, runtime)
                self.clock.observe(info, True)
                if start > 0:
                    self.clock.transport("PLAYING", start)
            return True
        except Exception:  # noqa: BLE001 - refused native LOAD follows the normal recovery path
            error_log.log("Native YouTube playback could not be confirmed", exc_info=True,
                          code="cast.backend_failure")
            return False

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
        if self._native_unconfirmed and args[0] in {"play", "pause", "seek", "stop"}:
            return False
        if self._youtube_session is not None and args[0] in {"play", "pause", "seek", "stop"}:
            info = self._own_backend("info")(self._device, timeout=2)
            if native_youtube.session(info) != self._youtube_session:
                return False  # never control a replacement video or unrelated app
        return bool(castctl.command(self._device, *args, timeout=TRANSPORT_TIMEOUT)[0])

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
        stream = self.clock.stream_time(position)
        if stream is None:
            return True
        with self._lock:
            session = self._session
        if getattr(getattr(session, "state", None), "mode", None) != "transcode":
            return False  # a direct cast is one seekable file
        try:
            progress = session.progress()
            encoded, finished = float(progress.out_time), bool(progress.done)
        except Exception:  # noqa: BLE001 - unreadable progress is unknown, never "seekable"
            return True
        return not hls_window_contains(encoded, stream, finished=finished)

    def observe(self, info: dict | None, active: bool) -> None:
        """A status sample of the current stream (from ``receiver_watch``)."""
        self.clock.observe(info, active)
        self._note_audio(info)
        metrics = self._metrics
        if active and metrics is not None:
            metrics.observe_state(castctl.player_state(info), now=self._metrics_clock())

    def position(self) -> float | None:
        """Last confirmed source second of the current stream, or None."""
        return self.clock.value()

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

    def pace_view(self, media: str) -> dict | None:
        """The loaded stream's encode pace for the room status (cached; no I/O)."""
        with self._lock:
            session = self._session if self._loaded.is_set() else None
        return self.pace.view(session, media)

    def starving(self) -> bool:
        """The receiver never started, is buffering or has nearly played all that is encoded."""
        progress = getattr(self._session, "progress", None)
        return self.clock.starving(getattr(progress(), "out_time", None) if callable(progress) else None)

    def duration(self) -> float | None:
        """Source runtime of the current stream, or None."""
        return self.clock.duration()

    def set_volume(self, level: float) -> bool:
        """``level`` is the local API's 0..1; castctl and its backends take a whole percent."""
        if not math.isfinite(level):  # never send a guessed level
            return False
        percent = max(0, min(100, round(level * 100)))
        ok = self._command("volume", str(percent))
        if ok:
            self._audio = {**self._audio, "volume": percent}  # the receiver acknowledged it
        return ok

    def set_muted(self, muted: bool) -> bool:
        ok = self._command("volumemute", "true" if muted else "false")
        if ok:
            self._audio = {**self._audio, "muted": bool(muted)}
        return ok

    def has_volume_control(self) -> bool:
        return True  # every Cast receiver takes SET_VOLUME

    def _note_audio(self, info: dict | None) -> None:
        if not info:
            return
        volume = castctl.volume_percent(info)
        muted = castctl.volume_muted(info) if "volume_muted" in info else None
        self._audio = {"volume": volume if volume is not None else self._audio["volume"],
                       "muted": muted if muted is not None else self._audio["muted"]}

    def audio(self) -> dict:
        """Cached volume (whole percent) and mute; no receiver I/O."""
        return dict(self._audio)

    def refresh_audio(self) -> dict:
        """One bounded receiver read, then the cache (a toggle must not guess)."""
        if self._device and self._loaded.wait(LOAD_SETTLE_TIMEOUT):
            try:
                self._note_audio(castctl.info(self._device, timeout=2))
            except Exception:  # noqa: BLE001 - an audio probe must not raise into the portal
                pass
        return self.audio()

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
            # cancelled generation. Never send another blind STOP.
            accepted = self._cancelled_load_stopped
            self._cancelled_load_stopped = False
            return accepted
        return self._command("stop")

    def _stop_session(self, session, *, send_stop: bool) -> bool:
        self.pace.stop(session)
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

    # -- another sender's playback (#3920) ----------------------------------------
    def external_info(self, *, now: float | None = None) -> dict | None:
        """One status sample for external-cast observation, or None when unreachable.

        Attaches passively (never launches an app); a failed attach backs off
        ``ATTACH_RETRY`` seconds so an unreachable TV is not dialled every tick. With
        the pychromecast backend the read is its pushed cache, not receiver I/O."""
        now = time.monotonic() if now is None else now
        if not self._device:
            if now < self._attach_retry_at:
                return None
            try:
                self._attach()
            except Exception:  # noqa: BLE001 - observation is best effort, never a daemon crash
                self._attach_retry_at = now + ATTACH_RETRY
                return None
        try:
            info = self._own_backend("info")(self._device, timeout=2)
        except Exception:  # noqa: BLE001 - a status probe must not raise into the portal
            return None
        if info:
            self._note_audio(info)
        return info

    def _own_backend(self, name: str):
        """This receiver's own backend call (several receivers may be observed at once);
        the process-wide ``castctl`` route only when the backend lacks it."""
        method = getattr(self._backend, name, None)
        return method if callable(method) else getattr(castctl, name)

    def control_external(self, command: str, value: object = None) -> bool:
        """pause / resume / stop / seek / volume (0..1) / mute the receiver's current media,
        which another app started: raw receiver values, no local stream, clock or session."""
        if not self._device:
            return False
        if command in ("seek", "volume"):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not 0 <= value < 1e12):
                return False
            args = (("seek", str(float(value))) if command == "seek"
                    else ("volume", str(max(0, min(100, round(value * 100))))))
        elif command == "mute":
            if not isinstance(value, bool):
                return False
            args = ("volumemute", "true" if value else "false")
        else:
            action = {"pause": "pause", "resume": "play", "stop": "stop"}.get(command)
            if action is None:
                return False
            args = (action,)
        if not self._loaded.wait(LOAD_SETTLE_TIMEOUT):
            return False
        try:
            ok = bool(self._own_backend("command")(self._device, *args, timeout=TRANSPORT_TIMEOUT)[0])
        except Exception:  # noqa: BLE001 - a refused command, never a daemon crash
            return False
        if ok and command == "volume":
            self._audio = {**self._audio, "volume": int(args[1])}
        elif ok and command == "mute":
            self._audio = {**self._audio, "muted": value}
        return ok

    def close_idle(self) -> None:
        """Release an idle target without STOPping another sender's media."""
        self.retire()
        backend, self._backend = self._backend, None
        if backend is not None:
            if not self._passive:  # a passive observer never installed the process-wide helper
                castctl.set_cast_helper(None)
            backend.close()

    def close(self) -> None:
        self.stop()
        self.close_idle()
