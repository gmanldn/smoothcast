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

    def _apply_audio(self, attempts: int) -> None:
        from headless_owner import OWNER_ID  # the owner imports this module

        with self._lock:
            port = self._port
            state = self.room.snapshot()["playback"]
            if (self._closing or port is None or state["owner"] != OWNER_ID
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
