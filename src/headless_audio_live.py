"""Apply an audio setting change to the current headless cast. GTK-free.

The sound is baked into the encode, so a change restarts the stream at the current
position, as a subtitle change does. ``HeadlessOwner`` mixin; a burst of slider
edits makes one restart. A paused cast is left alone until it is resumed.
"""
from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

DEBOUNCE = 1.5  # seconds of quiet after the last edit
ATTEMPTS = 40   # one minute of waiting for a LOAD or a confirmed position


class AudioLiveMixin:
    """Needs the owner's ``_lock``, ``_port``, ``_closing``, ``_load_idle``, ``_schedule``,
    ``_restart_play``, ``room`` and ``settings``."""

    if TYPE_CHECKING:
        _lock: threading.Lock
        _port: Any
        _closing: bool
        _load_generation: int
        _load_idle: threading.Event
        _schedule: Callable[..., Callable[[], None]]
        _restart_play: Callable[[Any, str, float], dict]
        room: Any
        settings: Any
        _owner_id: str

    _cancel_audio: Callable[[], None] | None = None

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

    def _audio_due_locked(self, attempts: int) -> tuple[Any, str, int] | None:
        """(port, item, load generation) when a restart is wanted now. A cast paused from
        the room or the TV remote is left alone."""
        port = self._port
        state = self.room.snapshot()["playback"]
        if (self._closing or port is None or state["owner"] != self._owner_id
                or state["status"] != "playing"):
            return None  # paused applies on resume; the next LOAD reads the new settings anyway
        if not self._load_idle.is_set():  # that LOAD may have read the old settings
            self._arm_audio_locked(attempts - 1)
            return None
        if not self._audio_stale(port, state["item"]):
            return None
        shown = getattr(port, "playback_display", None)
        display = shown(state["item"]) if shown is not None else None
        if display is not None and display[2] == "PAUSED":  # paused on the TV: wait, no I/O
            self._arm_audio_locked(attempts)
            return None
        return port, state["item"], self._load_generation

    def _apply_audio(self, attempts: int) -> None:
        with self._lock:
            due = self._audio_due_locked(attempts)
        if due is None:
            return
        read = getattr(due[0], "live_state", None)
        live = read(due[1]) if read is not None else "PLAYING"  # outside the lock
        with self._lock:
            if self._audio_due_locked(attempts) != due or live == "":
                return  # something newer happened, or the TV is no longer on our stream
            port, item, _generation = due
            position = port.position() if live == "PLAYING" else None
            if position is None:  # paused or unreadable TV; never restart at 0
                self._arm_audio_locked(attempts - 1)
            else:
                self._restart_play(port, item, position)
