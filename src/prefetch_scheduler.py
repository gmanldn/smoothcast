"""Speculative next-item prefetch decision (#8193, slice 1).

One pure ``tick()``: given injected inputs it returns whether a speculative prefetch of the
next not-yet-local queue item may start, with a reason and a byte budget. It never blocks,
never touches the network or disk itself (the free-disk probe is injected), and keeps a
bounded trace of recent decisions. Nothing calls it yet; wiring lands in later slices.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from torrent_bandwidth import prefetch_allowance

TRACE_MAX = 32


@dataclass(frozen=True)
class TickDecision:
    start: bool
    reason: str
    budget_bytes: int = 0
    item_id: str | None = None


class PrefetchScheduler:
    """Holds the already-tried set, last start time and a bounded decision trace."""

    def __init__(self, trace_max: int = TRACE_MAX) -> None:
        self.last_start: float | None = None
        self.tried: set[str] = set()
        self.trace: deque[tuple[float, TickDecision]] = deque(maxlen=max(1, trace_max))

    def tick(self, *, next_item: str | None, playback: Callable[[], Any],
             free_disk: Callable[[], int], inflight: int, now: float,
             consent: bool) -> TickDecision:
        decision = self._decide(next_item, playback, free_disk, inflight, now, consent)
        if decision.start and next_item is not None:
            self.last_start = now
            self.tried.add(next_item)
        self.trace.append((now, decision))
        return decision

    def _decide(self, next_item, playback, free_disk, inflight, now, consent) -> TickDecision:
        if not consent:
            return TickDecision(False, "no-consent")
        if not next_item:
            return TickDecision(False, "no-next-item")
        if next_item in self.tried:
            return TickDecision(False, "already-tried", item_id=next_item)
        try:
            state = playback()
            free = int(free_disk())
        except Exception:  # noqa: BLE001 - injected probes must never break the tick
            return TickDecision(False, "probe-failed", item_id=next_item)
        budget, reason = prefetch_allowance(
            consent=consent, free_disk_bytes=free, inflight=inflight, playback=state,
            now=now, last_start=self.last_start)
        if budget <= 0:
            return TickDecision(False, reason, item_id=next_item)
        return TickDecision(True, reason, budget, next_item)
