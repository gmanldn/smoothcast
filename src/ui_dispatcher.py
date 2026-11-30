"""Coalesce worker results into bounded main-loop callback batches."""
from __future__ import annotations

from collections import deque
import threading
from typing import Callable


class CoalescingDispatcher:
    """Batch cross-thread UI deliveries behind scheduled main-loop callbacks."""

    def __init__(self, schedule: Callable[[Callable[[], bool]], object], *, batch_size: int = 64):
        if batch_size < 1:
            raise ValueError("dispatcher batch size must be positive")
        self._schedule = schedule
        self._batch_size = batch_size
        self._pending: deque[Callable[[], object]] = deque()
        self._lock = threading.Lock()
        self._scheduled = False
        self._closed = False
        self.errors: list[BaseException] = []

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
        except Exception:
            with self._lock:
                self._scheduled = False
                self._pending.clear()
            raise

    def _flush(self) -> bool:
        with self._lock:
            batch = [self._pending.popleft() for _ in
                     range(min(self._batch_size, len(self._pending)))]
            more = bool(self._pending) and not self._closed
            if not more:
                self._scheduled = False
        for callback in batch:
            try:
                callback()
            except Exception as exc:  # noqa: BLE001 - one bad UI callback must not strand the batch
                self.errors.append(exc)
        if more:
            self._schedule_flush()
        return False

    def shutdown(self) -> None:
        """Discard deliveries after the GTK owner begins closing."""
        with self._lock:
            self._closed = True
            self._pending.clear()
