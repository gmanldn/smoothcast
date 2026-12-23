"""The state owner's main-loop timers, without GTK (#2007). GTK-free to import.

Engine code schedules work on the single state owner through four calls with
GLib's semantics: ``idle_add``, ``timeout_add``, ``timeout_add_seconds`` and
``source_remove``. A callback runs on the owner thread; returning a truthy
value repeats it, a falsy value ends the source. Source ids are positive ints.

The calls delegate to one installed backend. The desktop installs the GLib
module itself (``cast_widgets``); a headless owner installs ``OwnerLoop``, a
small pure-Python loop that it runs on its owner thread. Calling before a
backend is installed raises: a timer that silently never fires would stall
the cast engine without a trace.
"""
from __future__ import annotations

from collections.abc import Callable
import heapq
import itertools
import sys
import threading
import time

_backend = None


def install(backend) -> None:
    """Select the owner's loop: the GLib module on the desktop, OwnerLoop headless."""
    global _backend
    _backend = backend


def installed():
    return _backend


def _loop():
    if _backend is None:
        raise RuntimeError("owner_loop has no backend: the state owner did not install its loop")
    return _backend


def idle_add(callback: Callable[..., object], *args) -> int:
    return _loop().idle_add(callback, *args)


def timeout_add(interval_ms: int, callback: Callable[..., object], *args) -> int:
    return _loop().timeout_add(interval_ms, callback, *args)


def timeout_add_seconds(interval_s: int, callback: Callable[..., object], *args) -> int:
    return _loop().timeout_add_seconds(interval_s, callback, *args)


def source_remove(source_id: int) -> bool:
    return _loop().source_remove(source_id)


class OwnerLoop:
    """Single-thread owner loop with GLib timer semantics, for a headless owner.

    ``run`` executes callbacks on the calling thread until ``quit``. Scheduling
    and removal are thread-safe. A callback that raises is reported through
    ``on_error`` and its source ends, so one failure never stops the owner.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 on_error: Callable[[BaseException], None] | None = None) -> None:
        self._clock = clock
        self._on_error = on_error
        self._condition = threading.Condition()
        self._heap: list[tuple[float, int, int]] = []  # (due, order, source id)
        self._sources: dict[int, tuple[float | None, Callable[..., object], tuple]] = {}
        self._ids = itertools.count(1)
        self._order = itertools.count()
        self._running = False
        self._owner: threading.Thread | None = None

    def _add(self, interval: float | None, callback, args) -> int:
        if not callable(callback):
            raise TypeError("owner loop callback must be callable")
        with self._condition:
            source = next(self._ids)
            self._sources[source] = (interval, callback, args)
            heapq.heappush(self._heap, (self._clock() + (interval or 0.0), next(self._order), source))
            self._condition.notify()
            return source

    def idle_add(self, callback, *args) -> int:
        return self._add(None, callback, args)

    def timeout_add(self, interval_ms: int, callback, *args) -> int:
        if type(interval_ms) is not int or interval_ms < 0:
            raise ValueError("timeout interval must be a non-negative int of milliseconds")
        return self._add(interval_ms / 1000.0, callback, args)

    def timeout_add_seconds(self, interval_s: int, callback, *args) -> int:
        if type(interval_s) is not int or interval_s < 0:
            raise ValueError("timeout interval must be a non-negative int of seconds")
        return self._add(float(interval_s), callback, args)

    def source_remove(self, source_id: int) -> bool:
        with self._condition:
            if self._sources.pop(source_id, None) is None:
                return False
            if self._compact_cancelled():
                # Recompute the sleep deadline when the heap head disappears.
                self._condition.notify()
            return True

    def _compact_cancelled(self) -> bool:
        """Called under the condition; amortise removal of dead timer tuples."""
        if not self._heap:
            return False
        if not self._sources:
            self._heap.clear()
            return True
        if len(self._heap) <= max(64, 2 * len(self._sources)):
            return False
        self._heap[:] = [entry for entry in self._heap if entry[2] in self._sources]
        heapq.heapify(self._heap)
        return True

    def is_owner_thread(self) -> bool:
        return threading.current_thread() is self._owner

    def run_pending(self) -> int:
        """Run every source due now, on the calling thread; returns how many ran."""
        ran = 0
        # One pass: sources (re-)armed during it wait for the next, so a
        # repeating idle source cannot starve quit() (#2413).
        with self._condition:
            now, last = self._clock(), next(self._order)
        while True:
            with self._condition:
                if not self._heap or self._heap[0][0] > now or self._heap[0][1] > last:
                    return ran
                _due, _order, source = heapq.heappop(self._heap)
                entry = self._sources.get(source)
                if entry is None:
                    continue  # removed before it fired
            interval, callback, args = entry
            try:
                again = callback(*args)
            except BaseException as exc:  # noqa: BLE001 - report, end the source, keep the owner alive
                again = False
                if self._on_error is not None:
                    try:
                        self._on_error(exc)
                    except Exception as report_exc:  # noqa: BLE001 - a bad reporter must not stop the owner
                        print(f"owner loop: error reporter failed: {report_exc!r} (while reporting {exc!r})",
                              file=sys.stderr)
            ran += 1
            with self._condition:
                if source not in self._sources:
                    continue  # removed by its own callback or another thread
                if again:
                    heapq.heappush(self._heap, (self._clock() + (interval or 0.0),
                                                next(self._order), source))
                else:
                    del self._sources[source]
                    self._compact_cancelled()

    def run(self) -> None:
        """Own the calling thread until ``quit``."""
        with self._condition:
            self._running = True
            self._owner = threading.current_thread()
        try:
            while True:
                self.run_pending()
                with self._condition:
                    if not self._running:
                        return
                    wait = None
                    if self._heap:
                        wait = max(0.0, self._heap[0][0] - self._clock())
                    self._condition.wait(wait)
                    if not self._running:
                        return
        finally:
            with self._condition:
                self._owner = None

    def quit(self) -> None:
        with self._condition:
            self._running = False
            self._condition.notify_all()
