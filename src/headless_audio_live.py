"""Apply an audio setting change to the current headless cast. GTK-free.

The sound is baked into the encode, so a change restarts the stream at the current
position, as a subtitle change does. ``HeadlessOwner`` mixin; a burst of slider
edits makes one restart. A paused cast is left alone until it is resumed.

Volume and mute asked for while that (or any) LOAD is in flight are held, latest
wins, and the load worker applies them once the receiver has settled (#9579).
"""
from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import error_log

DEBOUNCE = 1.5  # seconds of quiet after the last edit
ATTEMPTS = 40   # one minute of waiting for a LOAD or a confirmed position


class AudioLiveMixin:
    """Needs the owner's ``_lock``, ``_port``, ``_closing``, ``_load_idle``, ``_schedule``,
    ``_play``, ``room`` and ``settings``."""

    if TYPE_CHECKING:
        _lock: threading.Lock
        _port: Any
        _closing: bool
        _load_idle: threading.Event
        _schedule: Callable[..., Callable[[], None]]
        _play: Callable[..., dict]
        room: Any
        settings: Any
        _owner_id: str
        _audio_command: Callable[..., dict]
        last_error: str

    _cancel_audio: Callable[[], None] | None = None
    _held_audio: dict[str, tuple[Any, dict]] | None = None  # command -> (port, args)

    def _hold_audio(self, command: str, args: dict, expected_port) -> dict | None:
        """Keep a volume or mute for the load worker; None when no LOAD is in flight.
        The portal's mute has no value (a toggle): two taps during one LOAD cancel out,
        and one tap toggles from a fresh read after the LOAD."""
        with self._lock:
            port = self._port
            if (self._closing or port is None or self._load_idle.is_set()
                    or expected_port not in (None, port)):
                return None
            held = self._held_audio = self._held_audio or {}
            reply = {"accepted": True, "command": command}
            if command == "mute" and args.get("muted") is None:
                prior_port, prior = held.get(command, (None, {}))
                if prior_port is port:
                    if prior.get("muted") is None:
                        del held[command]
                        return reply
                    args = {"muted": not prior["muted"]}
            held[command] = (port, args)
            return reply

    def _take_held_audio_locked(self) -> tuple[str, Any, dict] | None:
        if not self._held_audio:
            return None
        command = next(iter(self._held_audio))
        return (command, *self._held_audio.pop(command))

    def _apply_held_audio(self, command: str, port, args: dict) -> None:
        """On the load worker, so it never overlaps a LOAD."""
        if self._closing or port is not self._port:
            return  # meant for a receiver we no longer hold
        try:
            ok = self._audio_command(port, command, args)["accepted"]
        except Exception:  # noqa: BLE001 - report it instead of losing the load worker
            error_log.log("Volume or mute after a load failed", exc_info=True)
            ok = False
        if not ok:
            self.last_error = f"The TV or speaker did not accept the {command} change. Try again."

    def audio_settings_changed(self) -> None:
        """Host audio settings were saved; apply them to what is playing, shortly."""
        with self._lock:
            self._arm_audio_locked(ATTEMPTS)

    def _arm_audio_locked(self, attempts: int) -> None:
        self._disarm_audio_locked()
        if attempts > 0 and not self._closing:
            self._cancel_audio = self._schedule(DEBOUNCE, functools.partial(self._apply_audio, attempts))

    def _disarm_audio_locked(self) -> None:
        cancel, self._cancel_audio = self._cancel_audio, None
        if cancel is not None:
            cancel()

    def _audio_stale(self, port, item: str) -> bool:
        stale = getattr(port, "audio_stale", None)
        return stale is not None and bool(stale(item, self.settings))

    def _apply_audio(self, attempts: int) -> None:
        with self._lock:
            port = self._port
            state = self.room.snapshot()["playback"]
            if (self._closing or port is None or state["owner"] != self._owner_id
                    or state["status"] != "playing"):
                return  # paused applies on resume; the next LOAD reads the new settings anyway
            if not self._load_idle.is_set():  # that LOAD may have read the old settings
                self._arm_audio_locked(attempts - 1)
            elif self._audio_stale(port, state["item"]):
                position = port.position()
                if position is None:  # never restart at 0
                    self._arm_audio_locked(attempts - 1)
                else:
                    self._play(port, state["item"], start=position)
