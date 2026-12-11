"""Bounded, off-foreground activity recorder (#822).

Callers enqueue compact events; a single runtime daemon drains them through a
sink on a sparse cadence. The queue is capped, so a stalled sink drops events
and reports the loss instead of growing without bound, and the caller never
blocks. ``start`` uses ``task_runtime`` so the worker is a supervised daemon,
not a raw thread.
"""
from __future__ import annotations

from collections import deque
from threading import Lock
from typing import Callable

import error_log
import task_runtime

MAX_QUEUE = 256
FLUSH_SECONDS = 30.0


class ActivityRecorder:
    """A bounded FIFO of events with per-event or atomic batch persistence."""

    def __init__(self, sink, *, capacity: int = MAX_QUEUE,
                 batch_sink: Callable[[tuple[tuple[str, dict], ...]], int | None] | None = None) -> None:
        self._sink = sink
        self._batch_sink = batch_sink
        self._queue: deque = deque()
        self._capacity = capacity
        self._queue_lock = Lock()
        self._drain_lock = Lock()
        self.dropped = 0

    def record(self, event_type: str, details: dict | None = None) -> bool:
        with self._queue_lock:
            if len(self._queue) >= self._capacity:
                self.dropped += 1
                return False
            self._queue.append((event_type, details or {}))
            return True

    def drain(self) -> int:
        """Persist everything queued; a sink failure is dropped and counted, never raised."""
        written = 0
        # Keep two drains from persisting later batches ahead of earlier ones.
        # Producers only hold the queue lock while the bounded queue is detached.
        with self._drain_lock:
            while True:
                with self._queue_lock:
                    batch = tuple(self._queue)
                    self._queue.clear()
                if not batch:
                    return written

                if self._batch_sink is not None:
                    try:
                        self._batch_sink(batch)
                        written += len(batch)
                        continue
                    except Exception:  # noqa: BLE001 - isolate a bad event through the normal sink
                        pass

                for event_type, details in batch:
                    try:
                        self._sink(event_type, details)
                        written += 1
                    except Exception:  # noqa: BLE001 - a sink failure must not stall the drain
                        self.dropped += 1

    def pending(self) -> int:
        with self._queue_lock:
            return len(self._queue)


def start(sink, *, runtime=None, interval: float = FLUSH_SECONDS,
          capacity: int = MAX_QUEUE, after_drain=None,
          batch_sink: Callable[[tuple[tuple[str, dict], ...]], int | None] | None = None
          ) -> ActivityRecorder:
    """Start a bounded recorder drained by a runtime daemon; returns the recorder."""
    runtime = runtime if runtime is not None else task_runtime.shared()
    recorder = ActivityRecorder(sink, capacity=capacity, batch_sink=batch_sink)
    scope = runtime.scope()

    def loop(scope):
        def drain_and_sample():
            recorder.drain()
            if after_drain is not None:
                try:
                    after_drain()
                except Exception:  # noqa: BLE001 - optional telemetry must not stop activity recording
                    error_log.log("Activity telemetry sample failed", exc_info=True,
                                  code="ui.telemetry_sample_failed")

        while not scope.wait(interval):
            drain_and_sample()
        drain_and_sample()                   # best-effort final drain on shutdown

    runtime.spawn_daemon("activity-recorder", scope, loop)
    return recorder
