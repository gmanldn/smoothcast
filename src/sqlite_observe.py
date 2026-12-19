"""Bounded process-local SQLite timings; no SQL, paths, keys or I/O.

Only the existing developer-enrolled sampler exports this aggregate. Each
instrumented operation counts once, not once per row. Separate process
generation avoids treating a mesh-service restart as a database counter reset.
"""
from __future__ import annotations

from bisect import bisect_left
from contextlib import contextmanager
import re
import secrets
import sqlite3
import threading
import time

BOUNDS = (1, 5, 10, 50, 100, 250, 1000)
BOUNDS_NS = tuple(n * 1_000_000 for n in BOUNDS)
OPERATIONS = ("replica_snapshot", "replica_changes", "replica_search",
              "replica_holders", "knowledge_get")
CACHE_RESULTS = ("ram_hit", "disk_hit", "miss", "error")
MAX_COUNTER = 2**53 - 1


def _busy(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    return ((isinstance(code, int) and code & 0xff in (5, 6))
            or (code is None and str(exc) in ("database is locked", "database table is locked")))


class Metrics:
    def __init__(self, *, clock=time.monotonic_ns):
        self._clock = clock
        self._generation = secrets.token_hex(8)
        self._lock = threading.Lock()
        self._operations = {name: {"wait": [0] * 8, "held": [0] * 8,
                                   "failed": 0, "busy": 0} for name in OPERATIONS}
        self._cache = dict.fromkeys(CACHE_RESULTS, 0)

    @contextmanager
    def operation(self, name, lock):
        """Measure owner-lock wait and hold, including SQL/commit/rollback time."""
        started = self._clock()
        failed = busy = False
        with lock:
            acquired = self._clock()
            try:
                yield
            except BaseException as exc:  # noqa: BLE001 - record and preserve original failure
                failed = True
                busy = isinstance(exc, sqlite3.Error) and _busy(exc)
                raise
            finally:
                ended = self._clock()
                wait = bisect_left(BOUNDS_NS, max(0, acquired - started))
                held = bisect_left(BOUNDS_NS, max(0, ended - acquired))
                # No callback takes a DB lock while holding the metrics lock.
                with self._lock:
                    row = self._operations[name]
                    row["wait"][wait] += 1
                    row["held"][held] += 1
                    row["failed"] += int(failed)
                    row["busy"] += int(busy)

    def cache_result(self, result):
        with self._lock:
            self._cache[result] += 1

    def snapshot(self):
        with self._lock:
            return {"generation": self._generation, "bucket_upper_ms": list(BOUNDS),
                    "operations": {name: {"wait": list(row["wait"]), "held": list(row["held"]),
                                          "failed": row["failed"], "busy": row["busy"]}
                                   for name, row in self._operations.items()},
                    "cache_results": dict(self._cache)}


def valid(value):
    def counter(n):
        return type(n) is int and 0 <= n <= MAX_COUNTER

    if (not isinstance(value, dict)
            or set(value) != {"generation", "bucket_upper_ms", "operations", "cache_results"}
            or not isinstance(value["generation"], str)
            or not re.fullmatch(r"[0-9a-f]{16}", value["generation"])
            or value["bucket_upper_ms"] != list(BOUNDS)):
        return False
    operations, cache = value["operations"], value["cache_results"]
    if (not isinstance(operations, dict) or set(operations) != set(OPERATIONS)
            or not isinstance(cache, dict) or set(cache) != set(CACHE_RESULTS)
            or not all(counter(n) for n in cache.values())):
        return False
    for row in operations.values():
        if not isinstance(row, dict) or set(row) != {"wait", "held", "failed", "busy"}:
            return False
        if any(not isinstance(row[k], list) or len(row[k]) != len(BOUNDS) + 1
               or not all(counter(n) for n in row[k]) for k in ("wait", "held")):
            return False
        if (not counter(row["failed"]) or not counter(row["busy"])
                or not row["busy"] <= row["failed"] <= sum(row["held"]) == sum(row["wait"])):
            return False
    return True


metrics = Metrics()
