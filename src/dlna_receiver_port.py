"""GTK-free DLNA ``ReceiverPort`` for the headless daemon (#2007 step 3, DLNA parity).

``DlnaReceiverPort`` binds one UPnP MediaRenderer and drives it with the code the
desktop uses: ``dlna.negotiate_media_type``, ``dlna.Session`` (prepare, serve over
the progressive HTTP server, ``SetAVTransportURI`` + ``Play``) and the
AVTransport/RenderingControl calls ``dlna.pause/play/seek/volume/stop``. It adds
no second engine. ``view()`` is the status view the portal reads (host, state,
has_info, active); ``DlnaStatusPoller`` feeds the renderer's transport state and
position into the room through ``RoomService.observe_receiver_status`` (the same
call the desktop status watcher makes), so the published status follows a TV.

Failures are refused, never raised, like ``CastReceiverPort``: a refused LOAD logs
the catalogue code the desktop path surfaces (``cast.no_supported_format``,
``dlna.*``) and leaves a plain sentence in ``last_error``.
"""
from __future__ import annotations

import math
import pathlib
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import config_defaults
import dlna
from dlna_subtitles import DlnaSubtitlesMixin
import error_log
import media_probe_slots
import streamer
import task_runtime

POLL_INTERVAL_S = 1.5
END_WINDOW_S = 5.0  # a stop this close to a known length is the item ending (#9947)
NO_FORMAT = "The receiver advertises no supported MP4 or MPEG-TS format. Choose another receiver."
REFUSED = "The receiver did not accept the media."


def resolve_renderer(location: str) -> dlna.Renderer:
    """Fetch and parse a renderer description (private LAN only, as discovery does)."""
    host = urlsplit(location).hostname or ""
    return dlna.parse_renderer(dlna._http_get(location, expected_host=host), location, host)


class _Playback:
    """What the poller has seen of one LOAD, to tell a natural end from a stop (#9947)."""

    def __init__(self, media: str, on_end: Callable[[str], None] | None) -> None:
        self.media, self.on_end = media, on_end
        self.near_end = False  # last seen PLAYING (not paused) within the end window
        self.stops = 0  # consecutive stopped readings after that
        self.ended = False  # reported: its stopped readings are the owner's to settle

    def sample(self, info: dict | None) -> tuple[bool, bool]:
        """``(withhold this reading from the room, report the end now)``."""
        state = info.get("player_state") if info else None
        if state == "IDLE":
            if self.ended:
                return True, False
            if not self.near_end or self.on_end is None:
                return False, False
            self.stops += 1
            self.ended = self.stops >= 2
            # Withheld: an idle room would make the owner drop the finished event.
            return True, self.ended
        self.stops = 0
        if self.ended and state in {"PLAYING", "PAUSED", "BUFFERING"}:  # restarted at the TV
            self.ended, self.near_end, self.on_end = False, False, None
        elif info and state == "PLAYING":
            position, duration = info.get("current_time"), info.get("duration")
            # 0.0 is also what an unreadable clock parses to.
            self.near_end = bool(position and duration and duration - position <= END_WINDOW_S)
        elif state == "PAUSED":
            self.near_end = False
        return False, False


class DlnaReceiverPort(DlnaSubtitlesMixin):
    def __init__(self, renderer: dlna.Renderer, *, cfg: dict | None = None,
                 session_factory: Callable[[], Any] = dlna.Session,
                 probe: Callable[[pathlib.Path], Any] | None = None,
                 local_ip: Callable[[str], str] | None = None) -> None:
        self.renderer = renderer
        self.host = renderer.host
        self.name = renderer.key
        self.last_error = self.load_refusal = ""
        self._cfg = dict(config_defaults.DEFAULTS if cfg is None else cfg)
        self._session_factory = session_factory
        self._probe = probe or (lambda path: streamer.ffprobe(path))
        self._local_ip = local_ip or (lambda host: streamer.host_ip(host))
        self._session: Any = None
        self._playback: _Playback | None = None
        # Called with the media once it ends by itself; each LOAD keeps the one set for it.
        self.on_media_end: Callable[[str], None] | None = None
        self._lock = threading.RLock()
        self._audio: dict = {"volume": None, "muted": None}  # last acknowledged or observed
        self._loaded = threading.Event()  # clear while an accepted play is still loading
        self._loaded.set()
        self._poller: DlnaStatusPoller | None = None
        self._set_up_subtitles()

    # -- ReceiverPort -------------------------------------------------------
    def begin_load(self) -> None:
        self._loaded.clear()

    def load(self, media: str, start: float = 0.0) -> bool:
        try:
            return self._load(media, start)
        finally:
            self._loaded.set()

    def _load(self, media: str, start: float) -> bool:
        self.last_error = self.load_refusal = ""
        self.forget_preparation()
        on_end = self.on_media_end
        with self._lock:
            self._seen = None
            self._playback = None  # replaced: nothing it reads now is an end
        path = pathlib.Path(media)
        session = None
        try:
            try:
                media_type = dlna.negotiate_media_type(self.renderer)
            except dlna.DlnaError:
                self._refuse(NO_FORMAT, "cast.no_supported_format")
                return False
            info = self._probe(path)
            subtitles = self.engine_subtitles(media, info)
            session = self._session_factory()
            session.start(
                info, renderer=self.renderer, local_ip=self._local_ip(self.renderer.host),
                offset=start, title=path.stem, audio_profile=self._cfg["audio"],
                media_type=media_type, **subtitles)
        except Exception as exc:  # noqa: BLE001 - any engine failure is a refused LOAD, never a daemon crash
            code = getattr(exc, "code", None) or "dlna.load_failed"
            self.load_refusal = media_probe_slots.refusal_words(exc)  # the renderer was never asked
            self._refuse(self.load_refusal or REFUSED, code)
            error_log.log("Headless DLNA load failed", exc_info=True, code=code)
            return False
        with self._lock:
            previous, self._session = self._session, session
            self._playback = _Playback(media, on_end)
            self._began = (start, time.monotonic())
        self.measure_speed(media)
        if previous is not None:
            self._stop_session(previous, send_stop=False)
        return True

    def _refuse(self, sentence: str, code: str) -> None:
        self.last_error = sentence
        error_log.log(f"Headless DLNA refused ({code})", code=code)

    def _command(self, action: Callable[..., None], *args) -> bool:
        self._loaded.wait(60)  # bounded: a wedged LOAD must not wedge the owner forever
        try:
            action(self.renderer, *args)
        except dlna.DlnaError:
            return False
        return True

    def _forget_end(self) -> None:
        """Our own command moves or halts playback: earlier readings prove nothing."""
        with self._lock:
            if self._playback is not None:
                self._playback = _Playback(self._playback.media, self._playback.on_end)

    def _interrupting(self, action: Callable[..., None], *args) -> bool:
        self._loaded.wait(60)
        self._forget_end()
        ok = self._command(action, *args)
        self._forget_end()  # a reading taken while the command was in flight
        return ok

    def pause(self) -> bool:
        return self._interrupting(dlna.pause)

    def resume(self) -> bool:
        return self._command(dlna.play)

    def seek(self, position: float) -> bool:
        return self._interrupting(dlna.seek, position)

    def set_volume(self, level: float) -> bool:
        """``level`` is 0..1 (the portal scale); RenderingControl wants a percentage."""
        if not self.renderer.supports_rendering_control:
            return False  # the desktop hides the volume control for such a renderer
        percent = max(0.0, min(1.0, float(level))) * 100
        ok = self._command(dlna.volume, percent)
        if ok:
            self._audio = {**self._audio, "volume": int(round(percent))}
        return ok

    def set_muted(self, muted: bool) -> bool:
        if not self.renderer.supports_rendering_control:
            return False
        ok = self._command(dlna.set_muted, bool(muted))
        if ok:
            self._audio = {**self._audio, "muted": bool(muted)}
        return ok

    def has_volume_control(self) -> bool:
        return bool(self.renderer.supports_rendering_control)

    def audio(self) -> dict:
        """Cached volume (whole percent) and mute; no receiver I/O."""
        return dict(self._audio) if self.has_volume_control() else {"volume": None, "muted": None}

    def fresh_volume(self) -> int | None:
        """Whole percent read from the renderer now, or None; never the cache."""
        info = self.poll() if self.has_volume_control() else None
        level = info.get("volume_level") if info else None
        return int(round(level * 100)) if isinstance(level, (int, float)) else None

    def refresh_audio(self) -> dict:
        """One bounded RenderingControl read, then the cache."""
        if self.has_volume_control():
            self.poll()
        return self.audio()

    def _read_mute(self) -> bool | None:
        try:
            reply = dlna._soap(self.renderer, "GetMute", {"InstanceID": "0", "Channel": "Master"},
                               rendering=True)
            return dlna._value(reply, "CurrentMute").strip().lower() in {"1", "true"}
        except Exception:  # noqa: BLE001 - mute is optional; unknown stays unknown
            return None

    def stop(self) -> bool:
        self.forget_preparation()
        self._loaded.wait(60)
        with self._lock:
            session, self._session = self._session, None
            self._playback = None
        if session is None:
            return False
        # Session.stop sends Stop only if this session owns the renderer (SetAVTransportURI
        # succeeded), then closes the HTTP server and scratch; a late failure is not an error.
        self._stop_session(session, send_stop=True)
        return True

    def _stop_session(self, session, *, send_stop: bool) -> None:
        try:
            session.stop(self.name, send_stop=send_stop)
        except Exception:  # noqa: BLE001 - cleanup must not mask the operation result
            error_log.log("Headless DLNA session stop failed", exc_info=True, code="dlna.stop_failed")

    # -- status ---------------------------------------------------------------
    @property
    def has_session(self) -> bool:
        with self._lock:
            return self._session is not None

    def poll(self) -> dict | None:
        """One transport read (state, current_time, duration, volume_level) or None if unreachable."""
        try:
            info = dlna.info(self.renderer)
        except Exception:  # noqa: BLE001 - a status probe must not raise into the portal
            return None
        if info is not None and self.has_volume_control():
            level = info.get("volume_level")
            muted = self._read_mute()
            self._audio = {
                "volume": int(round(level * 100)) if isinstance(level, (int, float)) else self._audio["volume"],
                "muted": muted if muted is not None else self._audio["muted"]}
        if info is not None and info.get("current_time"):
            self._seen = float(info["current_time"])
        return info

    # -- another controller's playback (#3920) -------------------------------------
    def external_info(self, *, now: float | None = None) -> dict | None:
        """One transport sample for external observation, or None while a LOAD is
        settling or the renderer is unreachable. The observer decides ownership from the
        room (a retired-but-kept session must not blind it after our item finished).
        ``dlna.info`` falls back to the renderer's own name as ``title``: that is not a
        media title, so it is dropped here."""
        if not self._loaded.is_set():
            return None
        info = self.poll()
        if isinstance(info, dict) and info.get("title") == self.renderer.name:
            info = {key: value for key, value in info.items() if key != "title"}
        return info

    def control_external(self, command: str, value: object = None) -> bool:
        """pause / resume / stop / seek / volume (0..1) / mute the renderer directly: the
        media was set by another control point, so there is no local session to stop."""
        if command in ("seek", "volume"):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                return False
            return (self._command(dlna.seek, float(value)) if command == "seek"
                    else self.set_volume(float(value)))
        if command == "mute":
            return isinstance(value, bool) and self.set_muted(value)
        action = {"pause": dlna.pause, "resume": dlna.play, "stop": dlna.stop}.get(command)
        return action is not None and self._command(action)

    def view(self) -> dict:
        """Host, state, has_info and active, as ``portal_host_ops.upload_target`` reads them."""
        info = self.poll()
        state = str(info["player_state"]) if info else "OFFLINE"
        return {"host": self.host, "state": state, "has_info": info is not None,
                "active": state in {"PLAYING", "BUFFERING"}}

    def start_polling(self, observe: Callable[[str, dict | None], None],
                      publish: Callable[[], None] = lambda: None,
                      interval: float = POLL_INTERVAL_S) -> None:
        """Feed ``observe(receiver, info)`` (``RoomService.observe_receiver_status``) while a
        session is live, then ``publish`` the portal status."""
        with self._lock:
            if self._poller is None:
                self._poller = DlnaStatusPoller(self, observe, publish, interval)
                self._poller.start()

    def close(self) -> None:
        self.close_subtitles()
        with self._lock:
            poller, self._poller = self._poller, None
        if poller is not None:
            poller.stop()
        self.stop()


class DlnaStatusPoller:
    """Polls one port on a daemon thread; ``tick`` is the unit tests drive directly."""

    def __init__(self, port: DlnaReceiverPort, observe: Callable[[str, dict | None], None],
                 publish: Callable[[], None], interval: float) -> None:
        self._port, self._observe, self._publish = port, observe, publish
        self._interval = interval
        self._done = threading.Event()
        self._scope: task_runtime.Scope | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        self._thread = runtime.spawn_daemon("dlna-poll", self._scope, lambda _scope: self._run(),
                                            thread_name="sc-dlna-poll")

    def stop(self) -> None:
        self._done.set()
        if self._scope is not None:
            self._scope.cancel()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=self._interval + dlna.SOAP_TIMEOUT_S + 1)

    def tick(self) -> bool:
        """Observe once while a session is live (the loop stops reading a TV nothing plays on)."""
        if not self._port.has_session or not self._port._loaded.is_set():
            return False
        playback = self._port._playback
        info = self._port.poll()
        if playback is not self._port._playback or not self._port._loaded.is_set():
            return False  # we loaded, stopped or sought meanwhile: the reading is stale
        withhold, ended = playback.sample(info) if playback is not None else (False, False)
        if info is not None:  # no title: it would replace the room's queue item (#9847)
            info = {key: info[key] for key in ("player_state", "current_time") if key in info}
        if not withhold:
            self._observe(self._port.name, info)
        self._publish()
        if ended:
            self._port.forget_preparation()
        if ended and playback is not None and playback.on_end is not None:
            playback.on_end(playback.media)  # no lock held: the owner may LOAD inline
        return True

    def _run(self) -> None:
        while not self._done.wait(self._interval):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - one bad observation must not end polling
                error_log.log_throttled("dlna-poll", "DLNA status poll failed",
                                        code="dlna.poll_failed")
