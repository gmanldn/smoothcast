"""How long each mesh rpc handler holds the loop (#1230). GTK-free, bounded, read-only.

A slow callback delays every urgent message behind it, so before any tuning of the control
transport the time must be attributable to a kind. Keep the last few samples per registered
kind (a bounded set) and count the ones slow enough to threaten the control-receipt budget.
"""
from __future__ import annotations

from collections import deque
import math

SAMPLES = 64
SLOW_S = 0.1


class HandlerTimes:
    def __init__(self) -> None:
        self.slow = 0
        self._samples: dict[str, deque[float]] = {}

    def track(self, kind: str) -> None:
        self._samples.setdefault(kind, deque(maxlen=SAMPLES))

    def note(self, kind: str, seconds: float) -> None:
        self._samples[kind].append(max(0.0, seconds))
        if seconds >= SLOW_S:
            self.slow += 1

    def snapshot(self) -> dict[str, dict[str, float]]:
        """Per kind: recent count, p95 and max in milliseconds."""
        out: dict[str, dict[str, float]] = {}
        for kind, samples in self._samples.items():
            if not samples:
                continue
            ordered = sorted(samples)
            p95 = ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)]
            out[kind] = {"count": len(ordered), "p95_ms": round(p95 * 1000, 3),
                         "max_ms": round(ordered[-1] * 1000, 3)}
        return out
