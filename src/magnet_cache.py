"""Short-lived cache of magnet search answers, so a repeat Find costs no egress (#8137).

Only non-empty, fully successful answers are kept, per normalised query and per policy.
Entries expire after ``TTL`` and the cache is bounded; rows are copied on the way in and out,
with the source coverage they were found with.
"""
from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict

import find_schema

TTL = 600.0
MAX_ENTRIES = 32


class Cache:
    def __init__(self, *, ttl: float = TTL, size: int = MAX_ENTRIES, clock=time.monotonic, wall=time.time):
        # Seed stamps are wall-clock: they age even while the monotonic TTL stands still (suspend).
        self.ttl, self.size, self.clock, self.wall = ttl, size, clock, wall
        self._rows: OrderedDict[tuple, tuple[float, int, list]] = OrderedDict()
        self._write_serial = 0
        self._lock = threading.Lock()

    def get(self, key: tuple) -> list | None:
        with self._lock:
            hit = self._rows.get(key)
            if hit is None:
                return None
            if self.clock() - hit[0] >= self.ttl:
                del self._rows[key]
                return None
            self._rows.move_to_end(key)
            now = self.wall()
            rows = copy.deepcopy(hit[2])
            rows[:] = [find_schema.expire_seeds(row, now) for row in rows]
            return rows

    def put(self, key: tuple, rows: list) -> None:
        if not rows:
            return
        with self._lock:
            self._write_serial += 1
            self._rows[key] = (self.clock(), self._write_serial, copy.deepcopy(rows))
            self._rows.move_to_end(key)
            while len(self._rows) > self.size:
                self._rows.popitem(last=False)

    def discard(self, key: tuple) -> None:
        with self._lock:
            self._rows.pop(key, None)

    def lookup(self, identity: str) -> dict | None:
        """Copy an exact, unexpired public search result without retaining a new query."""
        with self._lock:
            now = self.clock()
            # LRU reads change eviction priority, not observation recency.
            for stamp, _, rows in sorted(self._rows.values(), key=lambda entry: -entry[1]):
                if now - stamp >= self.ttl:
                    continue
                for row in rows:
                    if isinstance(row, dict) and row.get("id") == identity:
                        return find_schema.expire_seeds(copy.deepcopy(row), self.wall())
        return None

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()


class PublisherRetry:
    """Bounded, process-local retry state for fixed, reviewed publisher identities.

    A cooldown is not a negative catalogue answer. Use a monotonic clock so a
    wall-clock adjustment cannot indefinitely suppress a source.
    """

    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self._failures: OrderedDict[str, tuple[int, float]] = OrderedDict()
        self._lock = threading.Lock()

    def ready(self, identity: str) -> bool:
        with self._lock:
            failure = self._failures.get(identity)
            return failure is None or self.clock() >= failure[1]

    def failed(self, identity: str) -> None:
        with self._lock:
            attempts = min(4, self._failures.get(identity, (0, 0.0))[0] + 1)
            self._failures[identity] = (attempts, self.clock() + 15 * 2 ** (attempts - 1))
            self._failures.move_to_end(identity)
            while len(self._failures) > 16:
                self._failures.popitem(last=False)

    def succeeded(self, identity: str) -> None:
        with self._lock:
            self._failures.pop(identity, None)
