"""Apply an audio setting change to the current headless cast. GTK-free.

The sound is baked into the encode, so a change restarts the stream at the current
position, as a subtitle change does. ``HeadlessOwner`` mixin; a burst of slider
edits makes one restart. A paused cast is left alone until it is resumed.

Volume and mute asked for while that (or any) LOAD is in flight are held, latest
wins, and the load worker applies them once the receiver has settled (#9579).
They die with their cast (Stop, failed LOAD, detach, another item) or with age.
"""
from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import error_log

DEBOUNCE = 1.5  # seconds of quiet after the last edit
ATTEMPTS = 40   # one minute of waiting for a LOAD or a confirmed position
HELD_TTL = 90.0  # seconds; an older held volume or mute is no longer what anyone asked for
END_MARGIN = 5.0  # seconds; a restream never starts closer than this to the end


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
        _audio_command: Callable[..., dict]
        last_error: str
        _clock: Callable[[], float]

    _cancel_audio: Callable[[], None] | None = None
    # command -> (port, item, args, held at, volume percent the receiver had then)
    _held_audio: dict[str, tuple[Any, str, dict, float, int | None]] | None = None
    _sending_mute: bool | None = None  # the held mute the load worker is sending now

    def _hold_audio(self, command: str, args: dict, expected_port) -> dict | None:
        """Keep a volume or mute for the load worker; None when no LOAD is in flight.
        A toggle becomes an explicit value here (latest wins), from cached state only:
        a receiver read would wait for the LOAD."""
        with self._lock:
            port = self._port
            if (self._closing or port is None or self._load_idle.is_set()
                    or expected_port not in (None, port)):
                return None
            held = self._held_audio = self._held_audio or {}
            read = getattr(port, "audio", None)
            cached = read() if read is not None else {}
            if command == "mute" and args.get("muted") is None:
                prior = held.get(command)
                muted = prior[2]["muted"] if prior and prior[0] is port else self._sending_mute
                if muted is None:
                    muted = cached.get("muted")
                if type(muted) is not bool:
                    return {"accepted": False, "reason": "mute_state_unknown", "command": command}
                args = {"muted": not muted}
            item = self.room.snapshot()["playback"]["item"]
            held[command] = (port, item, args, self._clock(), cached.get("volume"))
            return {"accepted": True, "command": command}

    def _drop_held_audio_locked(self, keep_item: str | None = None) -> None:
        """Forget held commands, except those meant for a restream of ``keep_item``."""
        self._held_audio = {command: entry for command, entry in (self._held_audio or {}).items()
                            if keep_item is not None and entry[1] == keep_item}

    def _take_held_audio_locked(self) -> tuple[str, Any, dict, int | None] | None:
        """Mute on goes first and unmute last, so no new level is ever heard unmuted."""
        now = self._clock()
        held = self._held_audio = {command: entry for command, entry in (self._held_audio or {}).items()
                                   if now - entry[3] <= HELD_TTL}
        if not held:
            return None
        mute = held.get("mute")
        command = "mute" if mute and (mute[2]["muted"] or len(held) == 1) else "volume"
        port, _item, args, _at, volume = held.pop(command)
        if command == "mute":
            self._sending_mute = args["muted"]
        return command, port, args, volume

    def _louder_than_a_later_change(self, port, level: float, held_volume: int | None) -> bool:
        """Whether the receiver's volume moved since the hold, to below the held level."""
        refresh = getattr(port, "refresh_audio", None)
        if held_volume is None or refresh is None:
            return False
        current = refresh().get("volume")
        return current is not None and current != held_volume and round(level * 100) > current

    def _apply_held_audio(self, command: str, port, args: dict, held_volume: int | None) -> None:
        """On the load worker, so it never overlaps a LOAD."""
        if self._closing or port is not self._port:
            return  # meant for a receiver we no longer hold
        try:
            if command == "volume" and self._louder_than_a_later_change(port, args["level"], held_volume):
                return  # someone turned it down on the TV since
            ok = self._audio_command(port, command, args)["accepted"]
        except Exception:  # noqa: BLE001 - report it instead of losing the load worker
            error_log.log("Volume or mute after a load failed", exc_info=True)
            ok = False
        finally:
            self._sending_mute = None
        with self._lock:
            if not ok and not self.last_error:  # never hide what already went wrong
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

    def _playhead(self, port, item: str) -> float | None:
        """Where the TV is now; the last reported position may be seconds old, or the start."""
        shown = getattr(port, "playback_display", None)
        display = shown(item) if shown is not None else None
        live = display is not None and display[2] == "PLAYING"
        position = display[0] if live and display[0] is not None else port.position()
        length = getattr(port, "duration", lambda: None)()
        if position is None or not length:
            return position
        return min(position, max(0.0, length - END_MARGIN))  # a stale report can run to the end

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
            position = self._playhead(port, item) if live == "PLAYING" else None
            if position is None:  # paused or unreadable TV; never restart at 0
                self._arm_audio_locked(attempts - 1)
            else:
                self._restart_play(port, item, position)
