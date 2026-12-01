"""Bounded transfer budgets and worker credit admission for LAN pacing (#1243).

GTK-free and I/O-free: measured signals in, a bounded send budget out. A peer
with no measurement is UNKNOWN, never assumed zero; an unhealthy peer is
throttled toward the reserve floor, never starved. Sampling is bounded so a busy
control loop cannot spin, and the rate is always clamped to
``[floor_bps, ceiling_bps]``. The controller is pure; shared credit admission waits only on bulk workers.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import threading
import time
from typing import Callable, Literal

State = Literal["unknown", "healthy", "congested", "unhealthy"]
DEFAULT_FLOOR_BPS = 64 * 1024
DEFAULT_CEILING_BPS = 256 * 1024 * 1024
MIN_SAMPLE_S = 0.05          # never re-decide faster than this, however often asked
STALE_SAMPLE_S = 5.0         # discard old measurements after a quiet interval
EWMA_WEIGHT = 0.25           # weight of the newest throughput sample
RTT_EXCESS_FACTOR = 2.0      # RTT this far above the monotonic baseline is congestion
RTT_EXCESS_SLACK_S = 0.05    # ignore sub-50 ms jitter


@dataclass(frozen=True)
class Signals:
    """One bounded measurement window; every field is observed, never estimated."""

    elapsed_s: float
    delivered_bytes: int
    rtt_s: float | None = None
    buffer_healthy: bool = True
    control_deadline_missed: bool = False


class PeerBudget:
    """Per-peer send budget with cautious additive increase and multiplicative decrease."""

    def __init__(self, *, floor_bps: int = DEFAULT_FLOOR_BPS,
                 ceiling_bps: int = DEFAULT_CEILING_BPS,
                 increase_divisor: int = 16, decrease_factor: float = 0.7) -> None:
        if (not 0 < floor_bps <= ceiling_bps or increase_divisor < 1
                or not 0.0 < decrease_factor < 1.0):
            raise ValueError("invalid budget bounds")
        self._floor = floor_bps
        self._ceiling = ceiling_bps
        self._increase = increase_divisor
        self._decrease = decrease_factor
        self._rate = floor_bps
        self._state: State = "unknown"
        self._rtt_baseline: float | None = None
        self._throughput: float | None = None
        self._since_sample = 0.0
        self._delivered = 0
        self._window_min_rtt: float | None = None
        self._window_max_rtt: float | None = None
        self._window_unhealthy = False
        self._throughput_age = 0.0
        self._rtt_age = 0.0

    @property
    def state(self) -> State:
        return self._state

    @property
    def rate_bps(self) -> int:
        return self._rate

    def observe(self, signals: Signals) -> int:
        """Aggregate short windows without losing urgent signals or inventing capacity."""
        if (type(signals.elapsed_s) not in (int, float)
                or not math.isfinite(signals.elapsed_s) or signals.elapsed_s < 0
                or type(signals.delivered_bytes) is not int
                or not 0 <= signals.delivered_bytes <= 2**63 - 1
                or (signals.elapsed_s == 0 and signals.delivered_bytes)
                or (signals.rtt_s is not None and (
                    type(signals.rtt_s) not in (int, float)
                    or not math.isfinite(signals.rtt_s) or signals.rtt_s < 0))):
            raise ValueError("invalid measurement window")
        self._since_sample += signals.elapsed_s
        self._delivered += signals.delivered_bytes
        self._window_unhealthy |= signals.control_deadline_missed or not signals.buffer_healthy
        if signals.rtt_s is not None:
            self._window_min_rtt = (signals.rtt_s if self._window_min_rtt is None
                                    else min(self._window_min_rtt, signals.rtt_s))
            self._window_max_rtt = (signals.rtt_s if self._window_max_rtt is None
                                    else max(self._window_max_rtt, signals.rtt_s))
        if self._since_sample < MIN_SAMPLE_S:
            return self._rate

        elapsed, delivered = self._since_sample, self._delivered
        low_rtt, high_rtt = self._window_min_rtt, self._window_max_rtt
        unhealthy = self._window_unhealthy
        self._since_sample, self._delivered = 0.0, 0
        self._window_min_rtt = self._window_max_rtt = None
        self._window_unhealthy = False

        self._throughput_age = 0.0 if delivered else self._throughput_age + elapsed
        self._rtt_age = 0.0 if low_rtt is not None else self._rtt_age + elapsed
        if self._throughput_age >= STALE_SAMPLE_S:
            self._throughput = None
            self._rate = self._floor
        if self._rtt_age >= STALE_SAMPLE_S:
            self._rtt_baseline = None

        if unhealthy:
            self._state = "unhealthy"
            self._rate = max(self._floor, int(self._rate * self._decrease))
            return self._rate

        if delivered:
            sample = delivered / elapsed
            self._throughput = (sample if self._throughput is None
                                else (1 - EWMA_WEIGHT) * self._throughput + EWMA_WEIGHT * sample)
        if low_rtt is not None:
            self._rtt_baseline = (low_rtt if self._rtt_baseline is None
                                  else min(self._rtt_baseline, low_rtt))
        if (self._rtt_baseline is not None and high_rtt is not None
                and high_rtt > self._rtt_baseline * RTT_EXCESS_FACTOR + RTT_EXCESS_SLACK_S):
            self._state = "congested"
            self._rate = max(self._floor, int(self._rate * self._decrease))
            return self._rate

        if not delivered:
            self._state = "unknown"  # no new throughput evidence: never probe upward
            return self._rate
        self._state = "healthy"
        self._rate = min(self._ceiling, self._rate + max(1, self._rate // self._increase))
        return self._rate


def max_min_share(demands: dict[str, int], ceiling: int) -> dict[str, int]:
    """Split a shared bottleneck ``ceiling`` (bytes/s) max-min fairly.

    Every peer is served equally until its demand is met; freed capacity is
    redistributed to the rest, and any remainder is handed out one unit at a
    time in sorted key order so the result is deterministic. No peer exceeds
    its demand and the total never exceeds the ceiling. Pure and I/O-free.
    """
    if type(ceiling) is not int or ceiling < 0:
        raise ValueError("invalid ceiling")
    result: dict[str, int] = {}
    unmet: dict[str, int] = {}
    for key, demand in demands.items():
        if type(demand) is not int or demand < 0:
            raise ValueError("invalid demand")
        result[key] = 0
        if demand > 0:
            unmet[key] = demand
    remaining = ceiling
    while remaining > 0 and unmet:
        share = remaining // len(unmet)
        if share <= 0:
            break
        for key in list(unmet):
            grant = min(unmet[key], share)
            result[key] += grant
            remaining -= grant
            unmet[key] -= grant
            if unmet[key] == 0:
                del unmet[key]
    for key in sorted(unmet):
        if remaining <= 0:
            break
        result[key] += 1
        remaining -= 1
    return result


class SharedCredit:
    """One aggregate token bucket for background workers sharing a bottleneck.

    Only admit() waits, and it must run on a bulk worker, not the control loop.
    Rate changes are explicit measured-policy inputs. No network I/O occurs
    under the lock. A small bounded burst prevents idle credit accumulation.
    """

    def __init__(self, rate_bps: int, *, burst_bytes: int = 65536,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._validate_rate(rate_bps)
        if type(burst_bytes) is not int or not 1 <= burst_bytes <= 1048576:
            raise ValueError("invalid credit burst")
        self._rate = rate_bps
        self._burst = burst_bytes
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last = clock()
        self._credit = 0.0

    @staticmethod
    def _validate_rate(rate_bps: int) -> None:
        if type(rate_bps) is not int or not 1 <= rate_bps <= DEFAULT_CEILING_BPS:
            raise ValueError("invalid credit rate")

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._last = max(now, self._last)
        self._credit = min(float(self._burst), self._credit + elapsed * self._rate)

    def set_rate(self, rate_bps: int) -> None:
        """Apply a new limit without retroactively accruing at the new rate."""
        self._validate_rate(rate_bps)
        with self._lock:
            self._refill()
            if rate_bps < self._rate:
                # Drop saved credits on congestion; do not release an old burst.
                self._credit = 0.0
            self._rate = rate_bps

    def admit(self, requested: int, cancelled: Callable[[], bool]) -> int:
        """Reserve bytes before reading; zero means cancellation only."""
        if type(requested) is not int or requested < 1:
            raise ValueError("invalid credit request")
        while not cancelled():
            with self._lock:
                self._refill()
                # Wait for a useful quantum rather than waking per byte.
                quantum = min(requested, self._burst, max(1, self._rate // 20))
                if self._credit >= quantum:
                    grant = min(requested, int(self._credit), self._burst)
                    self._credit -= grant
                    return grant
                delay = min(0.05, max(0.001, (quantum - self._credit) / self._rate))
            # Cancellation and rate changes are reconsidered within 50 ms.
            self._sleep(delay)
        return 0
