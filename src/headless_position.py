"""Translate receiver time into source seconds for headless HLS recovery."""
from __future__ import annotations

import math
import threading
import time

import playback_state


STARVE_LEAD = 6.0  # encoded seconds ahead of playback below which the receiver is running dry


class StreamClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.clear()

    def start(self, offset: float, duration: float, speed: float = 1.0, *, confirmed: bool = True) -> None:
        offset = max(0.0, offset) if math.isfinite(offset) else 0.0
        with self._lock:
            self._offset = self._position = offset
            self._duration = duration if math.isfinite(duration) and duration > 0 else None
            self._speed = speed if math.isfinite(speed) and speed > 0 else 1.0
            self._display_base, self._display_at = offset, time.monotonic()
            self._display_state, self._sample = ("PLAYING" if confirmed else "BUFFERING"), None

    def clear(self) -> None:
        with self._lock:
            self._offset, self._speed = 0.0, 1.0
            self._position = self._duration = None
            self._display_base, self._display_at = None, time.monotonic()
            self._display_state, self._sample = "IDLE", None

    def observe(self, info: dict | None, active: bool) -> None:
        """Keep the latest confirmed position when playback goes idle or offline."""
        current = (info or {}).get("current_time")
        state = str((info or {}).get("player_state") or "").upper()
        with self._lock:
            if self._position is None:
                return
            if not active:
                self._set_display_state("BUFFERING")
                return
            if state not in {"PLAYING", "PAUSED", "BUFFERING"}:
                state = self._display_state  # older ports may omit player_state
            try:  # an integer beyond float range is junk, not a position
                seconds = None if isinstance(current, bool) else float(current) if isinstance(current, (int, float)) else None
            except OverflowError:
                seconds = None
            if seconds is None:
                self._set_display_state(state)
                return
            position = playback_state.absolute_encoded_position(
                self._offset, seconds, self._duration or 0.0, speed=self._speed)
            if position is not None:
                # Cast can report a transient zero while the existing HLS
                # session re-buffers. Do not rewind recovery or the UI to its
                # original offset on that placeholder. An acknowledged seek
                # updates the display base, and a PLAYING sample is authoritative.
                if (state == "BUFFERING" and current == 0
                        and self._position > self._offset + 1
                        and self._display_base is not None
                        and self._display_base > self._offset + 1):
                    self._set_display_state("BUFFERING")
                    return
                self._position = position
                sample = (position, state)
                if sample != self._sample:
                    self._sample = sample
                    self._display_base, self._display_at = position, time.monotonic()
                    self._display_state = state

    def _project(self, now: float) -> float | None:
        value = self._display_base
        if value is None:
            return None
        if self._display_state == "PLAYING":
            value += max(0.0, now - self._display_at) * self._speed
        return min(value, self._duration) if self._duration is not None else value

    def _set_display_state(self, state: str) -> None:
        if state != self._display_state:
            now = time.monotonic()
            self._display_base, self._display_at = self._project(now), now
            self._display_state = state
            self._sample = None

    def transport(self, state: str, position: float | None = None) -> None:
        """Update the display anchor after an acknowledged transport command."""
        with self._lock:
            if self._display_base is None:
                return
            self._set_display_state(state)
            if position is not None:
                self._display_base = max(0.0, position)
                self._display_at = time.monotonic()
                self._sample = None

    def display(self) -> tuple[float | None, float, str]:
        """Projected source position, speed and state; no receiver I/O."""
        with self._lock:
            return self._project(time.monotonic()), self._speed, self._display_state

    def starving(self, encoded: object) -> bool:
        """Is the receiver short of media (#5549)? It never played past the start, it is
        buffering, or under ``STARVE_LEAD`` of the ``encoded`` stream seconds remain ahead."""
        with self._lock:
            if (self._position is None or isinstance(encoded, bool)
                    or not isinstance(encoded, (int, float))):
                return True
            played = (self._project(time.monotonic()) - self._offset) / self._speed
            return (self._position <= self._offset + 1 or self._display_state == "BUFFERING"
                    or encoded - played < STARVE_LEAD)

    def value(self) -> float | None:
        with self._lock:
            return self._position

    def duration(self) -> float | None:
        with self._lock:
            return self._duration

    def stream_time(self, source: float) -> float | None:
        """Receiver seconds for source second ``source``, if the HLS stream contains it."""
        with self._lock:
            elapsed = (source - self._offset) / self._speed
        return elapsed if elapsed >= 0 else None
