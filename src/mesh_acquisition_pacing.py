"""Aggregate pacing for background acquisition transfers (#5443).

Split from ``mesh_acquisition_transfer`` (#5527). One schedule shared by every
sending handler, driven by a conservative allowance for the sampled link.
"""
from __future__ import annotations

from collections.abc import Callable
import threading
import time


def background_rate(sample: dict, *, control_pressure: bool = False) -> int:
    """Conservative aggregate byte/s allowance, not a claim of available capacity."""
    mib = 1 << 20
    kind = sample.get("kind")
    rate = {"wired": 16 * mib, "wifi": 4 * mib}.get(kind, 2 * mib) if isinstance(kind, str) else 2 * mib
    speed = sample.get("speed_mbps")
    if type(speed) is int and speed > 0:
        # Reserve at least three quarters of the reported nominal link rate.
        rate = min(rate, speed * 1_000_000 // 32)
    wifi = sample.get("wifi") or {}
    quality = wifi.get("quality_percent")
    errors = sample.get("errors_per_s")
    if ((isinstance(quality, (int, float)) and quality < 40)
            or (isinstance(errors, (int, float)) and errors >= 1)):
        rate = min(rate, mib)
    # Negative feedback only: a missing observation cannot raise the old ceiling.
    return max(1, rate // 4 if control_pressure else rate)


class _BackgroundPacer:
    """One no-credit pacing schedule shared by all background HTTP handlers."""

    def __init__(self, rate: Callable[[], int], *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._rate, self._clock = rate, clock
        self._lock = threading.Lock()
        self._next = 0.0
        self._last_rate: int | None = None
        self._wait_s = 0.0

    def admit(self, size: int, wait: Callable[[float], bool]) -> bool:
        rate = self._rate()
        with self._lock:
            now = self._clock()
            self._next = max(now, self._next) + size / rate
            delay = self._next - now
            self._last_rate = rate
        # The server shutdown event interrupts the wait; no registry lock held.
        interrupted = wait(delay)
        with self._lock:
            self._wait_s += max(0.0, self._clock() - now)
        return not interrupted

    def diagnostics(self) -> dict:
        with self._lock:
            return {"rate_bytes_s": self._last_rate, "pacing_wait_s": self._wait_s}
