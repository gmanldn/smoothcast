"""Pure, bounded transfer budget for LAN pacing (#1243 slices 1-2).

GTK-free and network-free: measured signals in, a bounded send budget out, and a
shared credit bucket that paces background reads. A peer with no measurement is
UNKNOWN, never assumed zero; an unhealthy peer is throttled toward the reserve
floor, never starved. Sampling is bounded so a busy control loop cannot spin, and
the rate is always clamped to ``[floor_bps, ceiling_bps]``. It never invents
bandwidth and never performs network I/O; the bucket's wait uses an injected
sleep so tests stay deterministic.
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
DEFAULT_CREDIT_POLL_S = 0.02  # bound each cancellable wait between credit refills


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
            self._rate = self._floor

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

        if not delivered or low_rtt is None:
            # Throughput alone cannot establish control-plane health. Hold the
            # current rate through brief measurement gaps; stale RTT has already
            # returned it to the floor above. Never probe upward blindly.
            self._state = "unknown"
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


class CreditBucket:
    """Shared, bounded send credit for one bottleneck (for example one interface).

    Background copies draw credit before each socket read so a bulk transfer
    cannot oversubscribe a saturated link. Credit accrues at the background rate
    (``rate_bps`` minus ``reserve_bps``, the capacity withheld for control and
    playback) and is capped at ``burst_bytes`` so a paused flow cannot bank
    unbounded send rights. Matching ``house_fetch``'s optional ``admit_read``
    seam, :meth:`admit` waits on the caller's worker thread until a whole grant
    is available, then returns a positive grant no larger than the request, or
    ``0`` when cancelled. It must never be called on the GUI or urgent mesh
    thread. Time, waiting and the lock are injected so tests are deterministic.
    """

    def __init__(self, *, rate_bps: int, burst_bytes: int, reserve_bps: int = 0,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 poll_s: float = DEFAULT_CREDIT_POLL_S,
                 lock: threading.Lock | None = None) -> None:
        if (type(rate_bps) is not int or rate_bps <= 0
                or type(burst_bytes) is not int or burst_bytes <= 0
                or type(reserve_bps) is not int or not 0 <= reserve_bps < rate_bps
                or type(poll_s) not in (int, float)
                or not math.isfinite(poll_s) or poll_s <= 0):
            raise ValueError("invalid credit bucket bounds")
        self._rate_bps = rate_bps
        self._reserve_bps = reserve_bps
        self._background_bps = rate_bps - reserve_bps
        self._burst = burst_bytes
        self._clock = clock
        self._sleep = sleep
        self._poll = poll_s
        self._lock = lock if lock is not None else threading.Lock()
        self._credit = 0.0
        self._last = clock()

    @property
    def rate_bps(self) -> int:
        return self._rate_bps

    @property
    def reserve_bps(self) -> int:
        return self._reserve_bps

    @property
    def background_bps(self) -> int:
        return self._background_bps

    @property
    def burst_bytes(self) -> int:
        return self._burst

    def retune(self, rate_bps: int) -> None:
        """Follow a newly measured rate without discarding banked credit.

        Credit is preserved but clamped to the burst, so a rate drop cannot
        leave more than one burst of pre-paid send rights outstanding. The
        reserve must stay below the new rate or the background share vanishes.
        """
        if type(rate_bps) is not int or rate_bps <= self._reserve_bps:
            raise ValueError("invalid credit rate")
        with self._lock:
            self._refill()
            self._rate_bps = rate_bps
            self._background_bps = rate_bps - self._reserve_bps
            self._credit = min(self._credit, float(self._burst))

    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self._last
        self._last = now
        if elapsed > 0:
            self._credit = min(float(self._burst),
                               self._credit + elapsed * self._background_bps)

    def admit(self, requested: int, cancelled: Callable[[], bool]) -> int:
        """Reserve up to ``requested`` bytes, waiting cancellably for a whole grant.

        Returns a positive grant no larger than ``requested`` (and no larger than
        one burst), or ``0`` when ``cancelled()`` becomes true before a grant is
        ready. Raises ``ValueError`` for a non-positive or non-integer request.
        """
        if type(requested) is not int or requested <= 0:
            raise ValueError("invalid read request")
        target = min(requested, self._burst)
        while True:
            if cancelled():
                return 0
            with self._lock:
                self._refill()
                if self._credit >= target:
                    grant = min(requested, int(self._credit))
                    self._credit -= grant
                    return grant
            self._sleep(self._poll)

    def status(self) -> dict:
        """Bounded read-only snapshot for diagnostics; never performs I/O.

        ``reason`` is ``"ready"`` when a background read can proceed at once and
        ``"waiting"`` while credit refills; ``bytes_per_s`` is the background
        share left after the withheld control/playback reserve.
        """
        with self._lock:
            self._refill()
            credit = int(self._credit)
        return {
            "reason": "ready" if credit >= 1 else "waiting",
            "bytes_per_s": self._background_bps,
            "reserve_bps": self._reserve_bps,
            "burst_bytes": self._burst,
            "credit_bytes": credit,
        }

    def eta_s(self, requested: int) -> float:
        """Seconds until ``requested`` bytes (capped at one burst) can be granted."""
        if type(requested) is not int or requested <= 0:
            raise ValueError("invalid read request")
        target = min(requested, self._burst)
        with self._lock:
            self._refill()
            credit = self._credit
        return 0.0 if credit >= target else (target - credit) / self._background_bps


class SharedBudget:
    """One measured, per-interface budget shared by every background transfer.

    A single :class:`PeerBudget` decides the rate from measured signals (AIMD
    with hysteresis) and a single :class:`CreditBucket` hands out the shared
    send credit, so concurrent copies on one interface cannot each assume the
    whole link. Callers pace a copy by passing :meth:`admit` as
    ``house_fetch``'s ``admit_read``; it blocks on the caller's worker thread
    and must never run on the GUI or urgent mesh thread. The reserve must stay
    below the floor rate so the background share never reaches zero.
    """

    def __init__(self, *, burst_bytes: int, reserve_bps: int = 0,
                 floor_bps: int = DEFAULT_FLOOR_BPS,
                 ceiling_bps: int = DEFAULT_CEILING_BPS,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 poll_s: float = DEFAULT_CREDIT_POLL_S) -> None:
        if type(reserve_bps) is not int or not 0 <= reserve_bps < floor_bps:
            raise ValueError("reserve must be below the floor rate")
        self._peer = PeerBudget(floor_bps=floor_bps, ceiling_bps=ceiling_bps)
        self._bucket = CreditBucket(rate_bps=self._peer.rate_bps, burst_bytes=burst_bytes,
                                    reserve_bps=reserve_bps, clock=clock, sleep=sleep,
                                    poll_s=poll_s)

    @property
    def state(self) -> State:
        return self._peer.state

    @property
    def rate_bps(self) -> int:
        return self._peer.rate_bps

    def observe(self, signals: Signals) -> int:
        """Apply one measured window and retune the shared credit to the new rate."""
        rate = self._peer.observe(signals)
        if rate != self._bucket.rate_bps:
            self._bucket.retune(rate)
        return rate

    def admit(self, requested: int, cancelled: Callable[[], bool]) -> int:
        """Reserve up to ``requested`` bytes from the shared interface credit."""
        return self._bucket.admit(requested, cancelled)

    def status(self) -> dict:
        """Bounded read-only snapshot for diagnostics; never performs I/O."""
        return {**self._bucket.status(), "state": self._peer.state}

    def eta_s(self, requested: int) -> float:
        """Seconds until ``requested`` bytes can be granted at the current rate."""
        return self._bucket.eta_s(requested)

