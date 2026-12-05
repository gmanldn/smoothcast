"""Translate receiver time into source seconds for headless HLS recovery."""
from __future__ import annotations

import math
import threading

import playback_state


class StreamClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.clear()

    def start(self, offset: float, duration: float, speed: float = 1.0) -> None:
        offset = max(0.0, offset) if math.isfinite(offset) else 0.0
        with self._lock:
            self._offset = self._position = offset
            self._duration = duration if math.isfinite(duration) and duration > 0 else None
            self._speed = speed if math.isfinite(speed) and speed > 0 else 1.0

    def clear(self) -> None:
        with self._lock:
            self._offset, self._speed = 0.0, 1.0
            self._position = self._duration = None

    def observe(self, info: dict | None, active: bool) -> None:
        """Keep the latest confirmed position when playback goes idle or offline."""
        current = (info or {}).get("current_time")
        if not active or isinstance(current, bool) or not isinstance(current, (int, float)):
            return
        with self._lock:
            if self._position is None:
                return
            position = playback_state.absolute_encoded_position(
                self._offset, float(current), self._duration or 0.0, speed=self._speed)
            if position is not None:
                self._position = position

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
