"""Test-only virtual monotonic clock and deterministic synchronous fault timeline.

Inject the clock into real product code; do not replace global time or pretend
that this controls OS threads, sockets or real resource consumption.
"""
from __future__ import annotations

import heapq
import math
from typing import Callable


def _seconds(value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("time must be finite and nonnegative")
    return float(value)


class ScenarioClock:
    """Run named actions in timestamp order; equal timestamps use insertion order."""

    def __init__(self, start: float = 0.0, *, max_events: int = 1000):
        if type(max_events) is not int or max_events <= 0:
            raise ValueError("positive event budget required")
        self._now = _seconds(start)
        self._max_events = max_events
        self._sequence = 0
        self._running = False
        self._pending: list[tuple[float, int, str, Callable[[], None]]] = []
        self.trace: list[tuple[float, str]] = []

    def __call__(self) -> float:
        return self._now

    def at(self, when: float, name: str, action: Callable[[], None]) -> None:
        when = _seconds(when)
        if when < self._now or not name or not callable(action):
            raise ValueError("invalid scheduled event")
        if self._sequence >= self._max_events:
            raise RuntimeError("scenario event budget exhausted")
        self._sequence += 1
        heapq.heappush(self._pending, (when, self._sequence, name, action))

    def advance(self, seconds: float) -> None:
        """Advance to the requested time; on failure stop at the failing event."""
        if self._running:
            raise RuntimeError("recursive scenario advance")
        end = _seconds(self._now + _seconds(seconds))
        self._running = True
        try:
            while self._pending and self._pending[0][0] <= end:
                self._now, _, name, action = heapq.heappop(self._pending)
                self.trace.append((self._now, name))
                action()
            self._now = end
        finally:
            self._running = False
