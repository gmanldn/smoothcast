"""Source-timeline position of the daemon's one HLS stream (#3631, #3062, #2007). GTK-free leaf.

The desktop's rule, reused unchanged: a transcode stream starts at source
``offset`` (ffmpeg ``-ss``) but its receiver clock restarts at zero, so
``playback_state.absolute_encoded_position`` maps receiver ``current_time``
back to the source and ``PositionTracker`` holds the last *confirmed* second
(as ``cast_discovery`` feeds ``window.tracker``). Recovery retries resume there.
"""
from __future__ import annotations

import math
import threading

import castctl
import playback_state
from position_tracker import PositionTracker

class StreamClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tracker = PositionTracker()
        self._live = False
        self.offset = 0.0
        self._speed = 1.0

    def start(self, offset: float, duration: float, speed: float = 1.0) -> None:
        """A new stream began at source ``offset``; nothing is confirmed until it plays."""
        offset = max(0.0, offset) if math.isfinite(offset) else 0.0
        speed = speed if math.isfinite(speed) and speed > 0 else 1.0
        with self._lock:
            self.offset, self._speed, self._live = offset, speed, True
            self._tracker.start(offset, duration, playing=False, rate=speed)

    def clear(self) -> None:
        with self._lock:
            self._live, self.offset, self._speed = False, 0.0, 1.0
            self._tracker.clear()

    def observe(self, info: dict | None, active: bool) -> None:
        """One status sample of *our* stream. Inactive samples (idle, offline) freeze
        the clock at the last confirmed second instead of extrapolating past it."""
        with self._lock:
            if not self._live:
                return
            if not active:
                self._tracker.set_state(False)
                return
            current = (info or {}).get("current_time")
            if isinstance(current, bool) or not isinstance(current, (int, float)):
                return  # never invent a position the receiver did not report
            absolute = playback_state.absolute_encoded_position(
                self.offset, float(current), self._tracker.duration, speed=self._speed)
            if absolute is None:
                return
            self._tracker.device_update(absolute, self._tracker.duration or None, rate=self._speed)
            self._tracker.set_state(castctl.player_state(info) == "PLAYING")

    def value(self) -> float | None:
        """Last confirmed source second (extrapolated only while playing), or None."""
        with self._lock:
            return self._tracker.value() if self._live else None

    def duration(self) -> float | None:
        with self._lock:
            return (self._tracker.duration or None) if self._live else None

    def stream_time(self, source: float) -> float | None:
        """Receiver seconds for source second ``source``; None before the stream's start."""
        with self._lock:
            elapsed = (source - self.offset) / self._speed
        return elapsed if elapsed >= 0 else None
