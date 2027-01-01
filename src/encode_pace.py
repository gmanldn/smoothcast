"""Is the encoder keeping up with playback? Pure; no I/O, threads or clocks (#5549).

A transcode reads its source at the playback rate, so a healthy encoder's output
time advances about one second per wall second once its start burst is spent. An
encoder that keeps advancing but more slowly never trips the stall watchdog
("stopped advancing"), yet the receiver can never fill its buffer: the TV shows a
spinner for ever. ``Pace`` measures the output rate over a sliding window from
progress samples; ``label`` is the plain-words room status for it.
"""
from __future__ import annotations

import math
from collections import deque

WINDOW = 15.0       # seconds of wall clock one verdict spans: outlasts a short host hiccup
SLOW_BELOW = 0.85   # output seconds per wall second; below this the receiver starves
LABEL_LIMIT = 80    # the room page keeps at most this much of a state label


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


class Pace:
    """Feed ``observe(now, out_time)``; read ``rate()`` and ``slow()``."""

    def __init__(self, *, window: float = WINDOW, slow_below: float = SLOW_BELOW) -> None:
        self._window, self._slow_below = window, slow_below
        self._samples: deque[tuple[float, float]] = deque()
        self._done = False

    def reset(self) -> None:
        self._samples.clear()
        self._done = False

    def observe(self, now: float, out_time: object, done: bool = False) -> None:
        """``out_time`` is the encoder's output second; ``done`` once it wrote its last frame."""
        value = _number(out_time)
        if done:
            self._samples.clear()
            self._done = True  # a finished encode is never slow, whatever came before
            return
        if self._done:
            return
        stamp = _number(now)
        if value is None or value < 0 or stamp is None or stamp < 0:
            self._samples.clear()  # missing evidence cannot preserve a slow verdict
            return
        if self._samples:
            previous, output = self._samples[-1]
            if value < output or stamp < previous or stamp - previous > self._window:
                self._samples.clear()  # restart or a gap longer than a full window
            elif stamp == previous:
                self._samples.pop()  # coalesce same-clock samples
        self._samples.append((stamp, value))
        # Keep one sample at or before the window's start so the span covers the window.
        while len(self._samples) > 2 and stamp - self._samples[1][0] >= self._window:
            self._samples.popleft()

    def rate(self) -> float | None:
        """Output seconds per wall second over the last full window; None until one exists."""
        if len(self._samples) < 2:
            return None
        (start, first), (end, last) = self._samples[0], self._samples[-1]
        span = end - start
        return (last - first) / span if span >= self._window else None

    def slow(self) -> bool:
        rate = self.rate()
        return rate is not None and rate < self._slow_below


def starting(receiver: str, pace: dict | None) -> str:
    """Room status while a LOAD prepares; a step-down restart says why it restarted."""
    if (pace or {}).get("lighter"):
        return "This computer converted too slowly; starting a lighter picture…"
    return f"Starting on {receiver}…" if receiver else "Starting…"


def label(state: str, pace: dict | None) -> str:
    """Room status text. ``pace`` is the receiver port's ``pace_view``: ``rate`` (None
    while keeping up), ``lighter`` (already stepped down) and ``can_step_down``."""
    rate = _number((pace or {}).get("rate"))
    if rate is None:
        text = f"{state} · lighter picture for this computer" if (pace or {}).get("lighter") else state
    elif pace.get("can_step_down"):
        text = f"{state} · converting too slowly ({rate:.1f}x); a lighter picture is next"
    else:
        text = f"{state} · this computer converts the video too slowly ({rate:.1f}x)"
    return text[:LABEL_LIMIT]
