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
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import castctl
import config_defaults
import error_log
import headless_position
import streamer
from pychromecast_backend import PyChromecastBackend

DEFAULT_APP = "CC1AD845"  # the default media receiver
LOAD_SETTLE_TIMEOUT = 60.0  # longest a transport command waits for an accepted play's LOAD


class CastReceiverPort:
    def __init__(self, address: str, *, cfg: dict | None = None,
                 backend_factory: Callable[[Callable], Any] | None = None,
                 session_factory: Callable[[], Any] = streamer.Session) -> None:
        host, _, port = address.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError("receiver must be host:port")
        self.host, self.port = host, int(port)
        self.name = f"{host}:{port}"
        self._cfg = dict(config_defaults.DEFAULTS if cfg is None else cfg)
        self._session_factory = session_factory
        self._backend_factory = backend_factory
        self._backend: Any = None
        self._device = ""
        self._session: Any = None
        self.clock = headless_position.StreamClock()  # source position of the current stream
        self._lock = threading.RLock()
        self._loaded = threading.Event()  # clear while an accepted play is still loading
        self._loaded.set()
        self._load_cancel = threading.Event()
        self._audio: dict = {"volume": None, "muted": None}  # last acknowledged or observed

    # -- connection -------------------------------------------------------
    def _connect(self) -> str:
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
            castctl.set_backend(backend)
            found = backend.scan(timeout=0)
            if not found:
                raise OSError(f"receiver {self.name} did not answer")
            cast.wait(timeout=5)
            cast.start_app(DEFAULT_APP)
            castctl.set_cast_helper(lambda args: [
                sys.executable, str(pathlib.Path(__file__).with_name("headless_cast_helper.py")),
                self.name, *args])
            self._backend, self._device = backend, found[0].name
            return self._device

    # -- ReceiverPort -------------------------------------------------------
    def begin_load(self) -> None:
        """The owner accepted a play whose LOAD runs on a worker: hold transport commands
        until it settles, so an immediate pause is ordered after the LOAD, not refused."""
        self._load_cancel.clear()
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
        try:
            return self._load(media, start)
        finally:
            self._loaded.set()

    def _load(self, media: str, start: float) -> bool:
        # The owner arms cancellation before handing the LOAD to the worker.
        # Standalone synchronous callers retain the original probe contract.
        cancel = self._load_cancel if not self._loaded.is_set() else None
        cancel_kw = {"cancel": cancel} if cancel is not None else {}
        if cancel is not None and cancel.is_set():
            return False
        try:
            device = self._connect()
            if cancel is not None and cancel.is_set():
                return False
            info = streamer.ffprobe(pathlib.Path(media), **cancel_kw)
            if cancel is not None and cancel.is_set():
                return False  # preserve any previous stream for ordered shutdown
        except Exception:  # noqa: BLE001 - any engine failure is a refused LOAD, never a daemon crash
            error_log.log("Headless receiver load failed", exc_info=True, code="cast.backend_failure")
            return False
        # Retire the previous stream *before* starting the next, as cast_session does:
        # Session.stop clears shared HLS state (server, segments, playlist, session
        # record), so stopping it after the new start reset the new stream (#3369).
        with self._lock:
            previous, self._session = self._session, None
            self.clock.clear()
        if previous is not None:
            self._stop_session(previous, send_stop=False)
        if cancel is not None and cancel.is_set():
            return False
        session = None
        try:
            session = self._session_factory()
            cfg = self._cfg
            session.start_transcode(
                info, start, device=device, quality=cfg["quality"], audio_profile=cfg["audio"],
                subs_file=None, burn_subs=False, title=pathlib.Path(media).stem,
                device_ip=self.host, **cancel_kw)
        except Exception:  # noqa: BLE001 - any engine failure is a refused LOAD, never a daemon crash
            error_log.log("Headless receiver load failed", exc_info=True, code="cast.backend_failure")
            # Startup may have created an encoder, HLS server or helper before
            # raising. Retire that candidate while this LOAD still owns cleanup;
            # no remote STOP when the receiver's ownership is uncertain.
            if session is not None:
                self._stop_session(session, send_stop=False)
            return False
        state = getattr(session, "state", None)
        offset, speed = getattr(state, "offset", None), getattr(state, "speed", None)
        duration = getattr(info, "duration", None)
        with self._lock:
            self._session = session
            self.clock.start(offset if isinstance(offset, (int, float)) else start,
                             duration if isinstance(duration, (int, float)) else 0.0,
                             speed if isinstance(speed, (int, float)) else 1.0)
        return True

    def _command(self, *args: str) -> bool:
        # A timeout is not permission to send to an unsettled receiver.
        if not self._loaded.wait(LOAD_SETTLE_TIMEOUT) or not self._device:
            return False
        return bool(castctl.command(self._device, *args)[0])

    def pause(self) -> bool:
        return self._command("pause")

    def resume(self) -> bool:
        return self._command("play")

    def seek(self, position: float) -> bool:
        """``position`` is source time; the stream's clock began at its offset. Before
        that offset the desktop restarts the transcode at the target, and so do we."""
        stream = self.clock.stream_time(position)
        return stream is not None and self._command("seek", str(stream))

    def reload_at_seek(self, position: float) -> bool:
        """The current HLS stream cannot seek before its source offset."""
        return self.clock.stream_time(position) is None

    def observe(self, info: dict | None, active: bool) -> None:
        """A status sample of the current stream (from ``receiver_watch``)."""
        self.clock.observe(info, active)
        self._note_audio(info)

    def position(self) -> float | None:
        """Last confirmed source second of the current stream, or None."""
        return self.clock.value()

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
            self.clock.clear()
        if session is not None:
            self._stop_session(session, send_stop=False)

    def stop(self) -> bool:
        if not self.wait_loaded():
            return False  # never clear a session while its LOAD is still preparing
        with self._lock:
            session, self._session = self._session, None
            self.clock.clear()
        if session is not None:
            # Session.stop already sends STOP and returns its actual verdict.
            # Never issue a second STOP after the receiver may have changed apps.
            return self._stop_session(session, send_stop=True)
        if self._load_cancel.is_set():
            # A cancelled LOAD may have reached the receiver before its
            # confirmation failed. The engine attempts exact-URL cleanup.
            # Without a confirmed session, never send an additional blind STOP
            # or claim shutdown succeeded.
            return False
        return self._command("stop")

    def _stop_session(self, session, *, send_stop: bool) -> bool:
        try:
            return bool(session.stop(self._device, send_stop=send_stop))
        except Exception:  # noqa: BLE001 - cleanup must not mask the operation result
            error_log.log("Headless receiver session stop failed", exc_info=True, code="cast.backend_failure")
            return False

    # -- status view ----------------------------------------------------------
    def duration_for(self, media: str) -> float:
        """Duration of the matching loaded source, without querying the receiver."""
        state = getattr(self._session, "state", None)
        return state.duration if state is not None and state.file == str(pathlib.Path(media)) else 0.0

    def view(self) -> dict:
        """Host, state, has_info and active, as ``portal_host_ops.upload_target`` reads them."""
        info = None
        if self._device:
            try:
                info = castctl.info(self._device, timeout=2)
            except Exception:  # noqa: BLE001 - a status probe must not raise into the portal
                info = None
        state = castctl.player_state(info) if info else ("OFFLINE" if not self._device else "UNKNOWN")
        return {"host": self.host, "state": state, "has_info": info is not None,
                "active": bool(info) and castctl.is_playing(info)}

    def close_idle(self) -> None:
        """Release an idle target without STOPping another sender's media."""
        self.retire()
        backend, self._backend = self._backend, None
        if backend is not None:
            castctl.set_cast_helper(None)
            backend.close()

    def close(self) -> None:
        self.stop()
        self.close_idle()
