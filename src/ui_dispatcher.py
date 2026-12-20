"""Coalesce worker results into bounded main-loop callback batches."""
from __future__ import annotations

from collections import deque
import threading
import time
from typing import Callable

from task_runtime import ErrorJournal


class CoalescingDispatcher:
    """Batch cross-thread UI deliveries behind scheduled main-loop callbacks."""

    def __init__(self, schedule: Callable[[Callable[[], bool]], object], *, batch_size: int = 64,
                 clock: Callable[[], float] = time.monotonic):
        if batch_size < 1:
            raise ValueError("dispatcher batch size must be positive")
        self._schedule = schedule
        self._batch_size = batch_size
        self._clock = clock
        self._pending: deque[Callable[[], object]] = deque()
        self._lock = threading.Lock()
        self._scheduled = False
        self._closed = False
        self.errors = ErrorJournal()

    def __call__(self, callback: Callable[[], object]) -> None:
        schedule = False
        with self._lock:
            if self._closed:
                return
            self._pending.append(callback)
            if not self._scheduled:
                self._scheduled = True
                schedule = True
        if schedule:
            self._schedule_flush()

    def _schedule_flush(self) -> None:
        try:
            self._schedule(self._flush)
        except Exception:  # noqa: BLE001 - reset flush state on any schedule failure, then re-raise
            with self._lock:
                self._scheduled = False
                self._pending.clear()
            raise

    def _flush(self) -> bool:
        # A count cap alone allows many expensive callbacks to monopolise
        # GTK. Keep the scheduled flag throughout this flush, preserving FIFO
        # even when a callback or worker enqueues additional deliveries.
        deadline = self._clock() + 0.005
        for index in range(self._batch_size):
            with self._lock:
                if self._closed or not self._pending:
                    break
                if index and self._clock() >= deadline:
                    break
                callback = self._pending.popleft()
            try:
                callback()
            except Exception as exc:  # noqa: BLE001 - one bad UI callback must not strand the batch
                self.errors.append(("ui-callback", exc))
        with self._lock:
            more = bool(self._pending) and not self._closed
            if not more:
                self._scheduled = False
        if more:
            self._schedule_flush()
        return False

    def shutdown(self) -> None:
        """Discard deliveries after the GTK owner begins closing."""
        with self._lock:
            self._closed = True
            self._pending.clear()
