"""Bounded task runtime (ARCH-08, #696 first slice).

Executors per work class cap concurrency. Every task runs in a ``Scope`` that
carries a cancel flag and a deadline; ``Runtime.shutdown`` cancels all scopes and
waits at most ``budget`` seconds, never blocking the caller longer. Results go
through an injected ``deliver`` (the GTK dispatcher in the app) so UI updates stay
on one coalescing path. GTK-free.
"""
from __future__ import annotations

from collections import deque
import threading
from threading import current_thread
import time
import weakref
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable

# Discovery coordinators, protocol probes and nested description GETs must
# never wait for work submitted to their own saturated pool. Each description
# GET may hold a worker for the whole scan budget, so keep the former network
# width (4): a 2-wide lane let two slow renderers starve a fast one (#3872).
LIMITS = {"network": 4, "network_probe": 2, "discovery_protocol": 2,
          "discovery_detail": 4, "disk": 2, "cpu": 2, "media": 2,
          # One admitted magnet query: three built-ins plus the enrolled indexer
          # aggregate must enter together; a slow source must not occupy another slot.
          "catalogue": 4,
          # Enrolled Torznab indexers asked in parallel (their enrolment maximum);
          # the catalogue worker running the aggregate waits for them.
          "torznab": 8,
          # Stremio addon requests in one magnet search; the catalogue worker
          # running that search waits for them, so they need a lane of their own.
          "addons": 6,
          # Torrent reads inside a magnet search: the two Archive sources, three each.
          # Their own lane, because the catalogue workers wait for them.
          "archive_reads": 6,
          # Optional tracker scrapes cannot occupy live title search workers.
          "magnet_seed_probe": 2,
          # Independent Find metadata lanes must not wait behind torrent probes.
          "find_metadata": 4,
          # Slow library peers must not occupy the progressive-cast network lane.
          "mesh_search": 4,
          # Staging/verification must not consume ordinary network workers.
          "update": 1}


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
    def revoked(self) -> bool:
        """Explicit cancel or shutdown only; an expired deadline still delivers its result."""
        return self._cancel.is_set()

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


class ErrorJournal:
    """Bounded local diagnostic tail; never retain exception objects or messages.

    Writers append (task label, exception); readers see immutable
    (task label, exception type name) pairs. Direct result callbacks still
    receive the original exception. Snapshot counters include evicted entries.
    """

    CAPACITY = 64

    def __init__(self) -> None:
        self._recent: deque[tuple[str, str]] = deque(maxlen=self.CAPACITY)
        self._lock = threading.Lock()
        self._total = 0

    def append(self, entry: tuple[str, BaseException]) -> None:
        label, exc = entry
        # Never format exception arguments or copy its traceback, cause,
        # context or custom attributes (which can retain arbitrary objects).
        item = (label[:96] if type(label) is str else "unknown",
                type(exc).__name__[:80])
        with self._lock:
            self._recent.append(item)
            self._total += 1

    def snapshot(self) -> tuple[int, int, tuple[tuple[str, str], ...]]:
        with self._lock:
            return self._total, self._total - len(self._recent), tuple(self._recent)

    def __iter__(self):
        return iter(self.snapshot()[2])

    def __len__(self) -> int:
        with self._lock:
            return len(self._recent)

    def __repr__(self) -> str:
        total, dropped, recent = self.snapshot()
        return f"ErrorJournal(total={total}, dropped={dropped}, recent={recent!r})"


class Runtime:
    def __init__(self, deliver: Callable[[Callable[[], None]], None] | None = None,
                 limits: dict[str, int] | None = None):
        self._deliver = deliver or (lambda fn: fn())
        self._pools = {k: ThreadPoolExecutor(max_workers=n, thread_name_prefix=f"sc-{k}")
                       for k, n in (limits or LIMITS).items()}
        self._scopes: weakref.WeakSet[Scope] = weakref.WeakSet()
        self._futures: set[Future] = set()
        self._threads: list[threading.Thread] = []
        self._future_labels: dict[Future, str] = {}
        self._worker_context = threading.local()
        self._lock = threading.Lock()
        self._closed = False
        self.errors = ErrorJournal()
        # What was still running when the last shutdown budget expired, so a
        # budget miss names its offender instead of being anonymous (#1859).
        self.last_shutdown_overdue: tuple[str, ...] = ()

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
        """Run ``fn(scope)`` off-thread; ``on_done`` is delivered via the dispatcher.

        ``Future.result()`` returns the value produced by ``fn``.
        """
        def perform():
            result, error = None, None
            try:
                scope.check()
                result = fn(scope)
            except BaseException as exc:  # noqa: BLE001 - delivered to the owner, never lost
                error = exc
            if on_done is not None and not scope.revoked and not self._closed:
                def deliver():
                    if not scope.revoked and not self._closed:
                        try:
                            on_done(result, error)
                        except Exception as exc:  # noqa: BLE001 - callback failures stay with the runtime owner
                            self.errors.append(("delivery", exc))
                try:
                    self._deliver(deliver)
                except Exception as exc:  # noqa: BLE001 - dispatcher failure is observable by the owner
                    self.errors.append(("dispatcher", exc))
            return result

        def run():
            # submit holds this lock until its exact Future is assigned.
            with self._lock:
                self._worker_context.future = future
            try:
                return perform()
            finally:
                del self._worker_context.future

        with self._lock:
            if self._closed or scope.cancelled:
                return None
            if scope not in self._scopes:
                self._scopes.add(scope)
            future = self._pools[work_class].submit(run)
            self._futures.add(future)
            self._future_labels[future] = work_class
        # A completed future can invoke this callback immediately. Register
        # outside the lock to avoid re-entering it on the submitting thread.
        future.add_done_callback(self._forget_future)
        return future

    def _forget_future(self, future: Future) -> None:
        with self._lock:
            self._futures.discard(future)
            self._future_labels.pop(future, None)

    def spawn_daemon(self, name: str, scope: Scope, fn: Callable[[Scope], None], *,
                     thread_name: str | None = None, daemon: bool = True,
                     run_after_cancel: bool = False) -> threading.Thread | None:
        """Own a daemon loop or process cleanup task on a dedicated named thread.

        Not drawn from bounded pools. Loops should poll cancellation; shutdown cancels and joins
        within budget. ``run_after_cancel`` lets essential cleanup start after shutdown races.
        Set ``daemon=False`` only when process exit must wait for that cleanup. Errors are recorded.
        """
        def run():
            try:
                if not run_after_cancel:
                    scope.check()
                fn(scope)
            except Cancelled:
                pass
            except BaseException as exc:  # noqa: BLE001 - a dying daemon must be visible, not silent
                self.errors.append((name, exc))

        thread = threading.Thread(target=run, name=thread_name or f"sc-daemon-{name}", daemon=daemon)
        with self._lock:
            if self._closed or (scope.cancelled and not run_after_cancel):
                return None
            if scope not in self._scopes:
                self._scopes.add(scope)
            thread.start()
            self._threads = [t for t in self._threads if t.is_alive()] + [thread]
        return thread

    @property
    def daemon_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._threads if t.daemon and t.is_alive())

    def shutdown(self, budget: float = 1.0) -> bool:
        """Cancel everything, then wait up to ``budget`` s. True when all tasks finished.

        A miss is named: ``last_shutdown_overdue`` lists the pool work classes and
        daemon thread names that were still running when the budget expired, and
        the same detail is written once to the application error log so the
        offender is identifiable from the log alone (#1859).
        """
        with self._lock:
            self._closed = True
            scopes, futures, threads = list(self._scopes), list(self._futures), list(self._threads)
            labels = dict(self._future_labels)
        for scope in scopes:
            scope.cancel()
        end = time.monotonic() + budget
        clean = True
        overdue: list[str] = []
        # Cancel all queued jobs before waiting on any running job. Otherwise
        # a blocked worker leaves queued futures unresolved until the budget
        # expires, even though their scopes have already been cancelled.
        for future in futures:
            future.cancel()
        calling_future = getattr(self._worker_context, "future", None)
        for future in futures:
            if future.done():
                continue
            left = end - time.monotonic()
            if future is calling_future or left <= 0 or not _wait(future, left):
                clean = False
                overdue.append(f"pool:{labels.get(future, 'unknown')}")
        for thread in threads:
            # A managed daemon may itself initiate shutdown. It cannot join
            # itself, and remains overdue until it returns to its caller.
            if thread is not current_thread():
                thread.join(max(0.0, end - time.monotonic()))
            if thread.is_alive():
                clean = False
                overdue.append(f"thread:{thread.name}")
        for pool in self._pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        self.last_shutdown_overdue = tuple(dict.fromkeys(overdue))
        if not clean:
            self._report_overdue()
        return clean

    def _report_overdue(self) -> None:
        """Name the overdue tasks once; diagnostics must never break shutdown."""
        detail = ", ".join(self.last_shutdown_overdue) or "unidentified task"
        try:
            import error_log

            error_log.log(f"Task runtime shutdown budget missed: {detail}", exc_info=False,
                          code="runtime.shutdown_budget_missed")
        except Exception:  # noqa: BLE001 - logging must never change shutdown behaviour
            pass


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


def alongside(name: str, fn: Callable[[], object], *, timeout: float = 5.0) -> Callable[[], bool]:
    """Start the cleanup ``fn`` now on an owned thread; call the result to wait for it.

    The wait is bounded and returns False if ``fn`` is still running. When the
    runtime no longer admits threads, ``fn`` runs here before this returns.
    """
    runtime = shared()

    def run(_scope: Scope) -> None:
        fn()

    worker = runtime.spawn_daemon(name, runtime.scope(), run,
                                  thread_name=f"smoothcast-{name}", run_after_cancel=True)
    if worker is None:
        fn()
        return lambda: True

    def wait() -> bool:
        worker.join(timeout)
        return not worker.is_alive()

    return wait


def configure(deliver: Callable[[Callable[[], None]], None]) -> Runtime:
    """Install or update the process runtime's result dispatcher."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = Runtime(deliver)
        else:
            _SHARED.configure_delivery(deliver)
        return _SHARED
