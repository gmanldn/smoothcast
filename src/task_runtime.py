"""Bounded task runtime (ARCH-08, #696 first slice).

Executors per work class cap concurrency. Every task runs in a ``Scope`` that
carries a cancel flag and a deadline; ``Runtime.shutdown`` cancels all scopes and
waits at most ``budget`` seconds, never blocking the caller longer. Results go
through an injected ``deliver`` (the GTK dispatcher in the app) so UI updates stay
on one coalescing path. GTK-free.
"""
from __future__ import annotations

import threading
import time
import weakref
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable

LIMITS = {"network": 4, "disk": 2, "cpu": 2, "media": 2}


class Cancelled(Exception):
    pass


class Scope:
    """Owner of related tasks: cancel once, every task sees it."""

    def __init__(self, deadline: float | None = None, clock: Callable[[], float] = time.monotonic):
        self._cancel = threading.Event()
        self._clock = clock
        self._deadline = None if deadline is None else clock() + deadline

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set() or (self._deadline is not None and self._clock() >= self._deadline)

    def wait(self, timeout: float) -> bool:
        """Sleep up to ``timeout`` s, waking at once on cancel. True when cancelled (loop ``while not scope.wait(n)``)."""
        if self.cancelled:
            return True
        if self._deadline is not None:
            timeout = min(timeout, max(0.0, self._deadline - self._clock()))
        return self._cancel.wait(timeout) or self.cancelled

    def check(self) -> None:
        """Cooperative cancellation point for long tasks."""
        if self.cancelled:
            raise Cancelled()


class CoalescingDispatcher:
    """Batch cross-thread UI deliveries behind one scheduled main-loop callback."""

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


class Runtime:
    def __init__(self, deliver: Callable[[Callable[[], None]], None] | None = None,
                 limits: dict[str, int] | None = None):
        self._deliver = deliver or (lambda fn: fn())
        self._pools = {k: ThreadPoolExecutor(max_workers=n, thread_name_prefix=f"sc-{k}")
                       for k, n in (limits or LIMITS).items()}
        self._scopes: weakref.WeakSet[Scope] = weakref.WeakSet()
        self._futures: set[Future] = set()
        self._daemons: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._closed = False
        self.errors: list[tuple[str, BaseException]] = []

    def scope(self, deadline: float | None = None) -> Scope:
        scope = Scope(deadline)
        with self._lock:
            if self._closed:
                scope.cancel()
            else:
                self._scopes.add(scope)
        return scope

    def configure_delivery(self, deliver: Callable[[Callable[[], None]], None]) -> None:
        """Route future results through the application's main-context dispatcher."""
        with self._lock:
            self._deliver = deliver

    def submit(self, work_class: str, scope: Scope, fn: Callable[[Scope], object],
               on_done: Callable[[object, BaseException | None], None] | None = None) -> Future | None:
        """Run ``fn(scope)`` off-thread; ``on_done(result, error)`` is delivered via the dispatcher."""
        def run():
            result, error = None, None
            try:
                scope.check()
                result = fn(scope)
            except BaseException as exc:  # noqa: BLE001 - delivered to the owner, never lost
                error = exc
            if on_done is not None and not scope.cancelled and not self._closed:
                def deliver():
                    if not scope.cancelled and not self._closed:
                        try:
                            on_done(result, error)
                        except Exception as exc:  # noqa: BLE001 - callback failures stay with the runtime owner
                            self.errors.append(("delivery", exc))
                try:
                    self._deliver(deliver)
                except Exception as exc:  # noqa: BLE001 - dispatcher failure is observable by the owner
                    self.errors.append(("dispatcher", exc))

        with self._lock:
            if self._closed or scope.cancelled:
                return None
            if scope not in self._scopes:
                self._scopes.add(scope)
            future = self._pools[work_class].submit(run)
            self._futures.add(future)
        # A completed future can invoke this callback immediately. Register
        # outside the lock to avoid re-entering it on the submitting thread.
        future.add_done_callback(self._forget_future)
        return future

    def _forget_future(self, future: Future) -> None:
        with self._lock:
            self._futures.discard(future)

    def spawn_daemon(self, name: str, scope: Scope, fn: Callable[[Scope], None], *,
                     thread_name: str | None = None) -> threading.Thread | None:
        """Own a long-lived loop (accept loop, heartbeat, watcher) on a dedicated named thread.

        Not drawn from the bounded pools, so a daemon can never starve short tasks. ``fn(scope)``
        must poll ``scope.cancelled`` (or ``scope.check()``); ``shutdown`` cancels it and joins
        within the budget. An uncaught error ends the loop and is recorded on ``errors``.
        """
        def run():
            try:
                scope.check()
                fn(scope)
            except Cancelled:
                pass
            except BaseException as exc:  # noqa: BLE001 - a dying daemon must be visible, not silent
                self.errors.append((name, exc))

        thread = threading.Thread(target=run, name=thread_name or f"sc-daemon-{name}", daemon=True)
        with self._lock:
            if self._closed or scope.cancelled:
                return None
            if scope not in self._scopes:
                self._scopes.add(scope)
            thread.start()
            self._daemons = [t for t in self._daemons if t.is_alive()] + [thread]
        return thread

    @property
    def daemon_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._daemons if t.is_alive())

    def shutdown(self, budget: float = 1.0) -> bool:
        """Cancel everything, then wait up to ``budget`` s. True when all tasks finished."""
        with self._lock:
            self._closed = True
            scopes, futures, daemons = list(self._scopes), list(self._futures), list(self._daemons)
        for scope in scopes:
            scope.cancel()
        end = time.monotonic() + budget
        clean = True
        # Cancel all queued jobs before waiting on any running job. Otherwise
        # a blocked worker leaves queued futures unresolved until the budget
        # expires, even though their scopes have already been cancelled.
        for future in futures:
            future.cancel()
        for future in futures:
            if future.done():
                continue
            left = end - time.monotonic()
            if left <= 0 or not _wait(future, left):
                clean = False
        for thread in daemons:
            thread.join(max(0.0, end - time.monotonic()))
            if thread.is_alive():
                clean = False
        for pool in self._pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        return clean


def _wait(future: Future, timeout: float) -> bool:
    """True when ``future`` finished (success or error); False only on a timeout.

    Checked via ``future.done()`` rather than catching ``TimeoutError``: a task
    may itself raise ``TimeoutError`` (a real socket timeout), and before Python
    3.11 ``concurrent.futures.TimeoutError`` is not the builtin, so the exception
    type alone cannot tell a timeout from a task failure.
    """
    try:
        future.result(timeout)
    except BaseException:  # noqa: BLE001 - task errors are already delivered
        pass
    return future.done()


_SHARED: Runtime | None = None
_SHARED_LOCK = threading.Lock()


def shared() -> Runtime:
    """Process-wide runtime; the app may call ``configure(deliver)`` first to route results to GTK."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = Runtime()
        return _SHARED


def configure(deliver: Callable[[Callable[[], None]], None]) -> Runtime:
    """Install or update the process runtime's result dispatcher."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = Runtime(deliver)
        else:
            _SHARED.configure_delivery(deliver)
        return _SHARED
