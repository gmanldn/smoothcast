"""Service supervisor core (ARCH-04, #692): start, health, bounded stop, restart backoff.

GTK-free and clock-injected. A service is any object with ``start()``, ``healthy()``
and ``stop()``. ``stop`` runs on a helper thread so a hung service can never hold
the caller past ``hard_stop``; the service is then abandoned and reported ``stuck``.
The app-level instance lives in ``app_supervisor``; mesh uses ``mesh_supervised.MeshSupervised``.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

import task_runtime

STOPPED, RUNNING, FAILED, STUCK = "stopped", "running", "failed", "stuck"


class Service(Protocol):
    def start(self) -> None: ...
    def healthy(self) -> bool: ...
    def stop(self) -> None: ...


def _spawn(name: str, fn: Callable[[], None], scope: "task_runtime.Scope") -> None:
    """Run ``fn`` on a runtime-owned daemon thread under ``scope``.

    The shared runtime refuses new work once it is shut down, which is exactly when
    the window closes and services must still be stopped (#692). Never skip the
    call: that one case falls back to a plain daemon thread (the only raw thread
    here, allowlisted in tests/test_raw_threads.py).
    """
    if task_runtime.shared().spawn_daemon(name, scope, lambda _scope: fn(), thread_name=name,
                                          run_after_cancel=True) is None:
        threading.Thread(target=fn, name=name, daemon=True).start()


def bounded(fn: Callable[[], object], hard: float, *, name: str = "bounded") -> tuple[bool, BaseException | None]:
    """Run ``fn`` on a daemon thread; return ``(finished, error)`` within ``hard`` seconds.

    A call still running at the deadline is abandoned (``finished`` False) so a hung
    close can never hold the caller, e.g. window shutdown (#692).
    """
    done = threading.Event()
    failure: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - reported to the caller, never raised into it
            failure.append(exc)
        finally:
            done.set()

    scope = task_runtime.shared().scope()
    _spawn(name, run, scope)
    finished = done.wait(hard)
    scope.cancel()
    return finished, (failure[0] if failure else None)


@dataclass
class _Entry:
    service: Service
    graceful: float
    hard: float
    max_restarts: int
    stable_after: float = 60.0
    started_at: float = 0.0
    state: str = STOPPED
    restarts: int = 0
    next_retry: float = 0.0
    last_error: str = ""
    stuck_attempts: int = 0
    tick_inflight: bool = False
    stop_requested: bool = False
    stop_generation: int = 0
    start_timeout: float = 10.0
    # True while an abandoned start() is still running on its helper thread; a
    # restart is held back until it finishes and has been stopped (#2815).
    start_inflight: bool = False
    late_starts: int = 0


@dataclass
class Supervisor:
    clock: Callable[[], float] = time.monotonic
    backoff_base: float = 1.0
    backoff_cap: float = 30.0
    _services: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        import supervisor_health
        supervisor_health.register(self)   # live supervisors feed diagnostics (#2815)

    def add(self, name: str, service: Service, *, graceful: float = 1.0, hard: float = 3.0,
            max_restarts: int = 5, stable_after: float = 60.0,
            start_timeout: float = 10.0) -> None:
        self._services[name] = _Entry(service, graceful, hard, max_restarts, stable_after,
                                      start_timeout=start_timeout)

    def adopt(self, name: str, service: Service, **limits) -> None:
        """Register an already-running service as RUNNING without calling ``start()``.

        Lets the supervisor monitor (tick) and later stop a service whose owner
        started it; replaces any previous entry of the same name (#2901).
        """
        self.add(name, service, **limits)
        entry = self._services[name]
        entry.state, entry.started_at = RUNNING, self.clock()

    def forget(self, name: str) -> None:
        """Drop a service its owner stopped deliberately so it is not probed or restarted."""
        self._services.pop(name, None)

    def start(self, name: str) -> str:
        """Start the named service within its configured deadline."""
        return self._start(name, self._services[name])

    def _start(self, name: str, entry: _Entry, *, generation: int | None = None) -> str:
        """Start within ``start_timeout`` seconds (<= 0 means unbounded).

        A start that is still running at the deadline is abandoned: the service is
        marked FAILED (retried with backoff once the straggler is done). Late-start
        rule: if the abandoned start() later returns normally, the service is stopped
        through its own ``stop()``, never left running unsupervised.
        """
        if entry.start_inflight or (entry.stop_requested and entry.state != STOPPED):
            return entry.state
        if generation is not None and generation != entry.stop_generation:
            return entry.state
        entry.stop_requested = False
        if entry.start_timeout <= 0:
            try:
                entry.service.start()
                entry.state, entry.last_error = RUNNING, ""
                entry.started_at = self.clock()
            except Exception as exc:  # noqa: BLE001 - a service failing to start is recorded and must not take the app down
                self._fail(entry, exc)
            return entry.state
        lock = threading.Lock()
        done = threading.Event()
        box: dict = {"abandoned": False, "error": None}

        def run() -> None:
            try:
                entry.service.start()
            except Exception as exc:  # noqa: BLE001 - reported to the caller
                box["error"] = exc
            with lock:
                late = box["abandoned"]
                done.set()
            if not late:
                return
            if box["error"] is None:
                # Started after we gave up on it: nobody supervises this instance.
                finished, err = bounded(entry.service.stop, entry.hard, name=f"late-stop-{name}")
                entry.late_starts += 1
                entry.last_error = ("start finished late; stopped" if finished and err is None
                                    else "start finished late; stop failed")
            entry.start_inflight = False

        entry.start_inflight = True
        start_scope = task_runtime.shared().scope()

        def run_scoped() -> None:
            try:
                run()
            finally:
                start_scope.cancel()

        _spawn(f"start-{name}", run_scoped, start_scope)
        done.wait(entry.start_timeout)
        with lock:
            if not done.is_set():
                box["abandoned"] = True
                self._fail(entry, f"start timed out after {entry.start_timeout:g}s")
                return entry.state
        entry.start_inflight = False
        if box["error"] is not None:
            self._fail(entry, box["error"])
        else:
            entry.state, entry.last_error = RUNNING, ""
            entry.started_at = self.clock()
        return entry.state

    def _fail(self, entry: _Entry, exc: BaseException | str) -> None:
        entry.state, entry.last_error = FAILED, str(exc)[:200]
        entry.next_retry = self.clock() + min(self.backoff_cap, self.backoff_base * 2 ** entry.restarts)

    def _retire(self, name: str, entry: _Entry, generation: int) -> None:
        """Stop an unhealthy/stuck instance; FAILED (retryable) on success, STUCK otherwise.

        STUCK is retried with backoff up to ``max_restarts`` times so a service whose
        stop() was merely slow can recover; a service that never stops stays STUCK
        (never started a second time) with ``stuck_attempts`` showing the retries.
        """
        if generation != entry.stop_generation:
            return
        finished, error = bounded(entry.service.stop, entry.hard, name=f"stop-unhealthy-{name}")
        if generation != entry.stop_generation:
            return
        if not finished or error is not None:
            entry.state = STUCK
            detail = (f"stop timed out after {entry.hard:g}s" if not finished
                      else f"stop failed: {type(error).__name__}")
            entry.last_error = detail[:200]
            entry.stuck_attempts += 1
            entry.next_retry = self.clock() + min(
                self.backoff_cap, self.backoff_base * 2 ** entry.stuck_attempts)
            return
        entry.stuck_attempts = 0
        self._fail(entry, entry.last_error or "health probe failed")

    def _tick_one(self, name: str, entry: _Entry) -> None:
        generation = entry.stop_generation
        if entry.stop_requested:
            return
        if entry.state == RUNNING:
            verdict: list[bool] = []
            finished, error = bounded(
                lambda e=entry: verdict.append(bool(e.service.healthy())),
                entry.graceful, name=f"probe-{name}")
            if generation != entry.stop_generation:
                return
            ok = finished and error is None and bool(verdict and verdict[0])
            if not finished:
                entry.last_error = f"health probe timed out after {entry.graceful:g}s"
            elif error is not None:  # a failing probe means unhealthy
                entry.last_error = str(error)[:200]
            if ok and entry.restarts and self.clock() - entry.started_at >= entry.stable_after:
                # A service that stayed healthy earns its restart budget back, so
                # occasional failures over a long uptime never exhaust it for good.
                entry.restarts = 0
            if not ok:
                # Retire the failed instance before a later restart (see _retire).
                self._retire(name, entry, generation)
        elif (entry.state == STUCK and entry.stuck_attempts <= entry.max_restarts
              and self.clock() >= entry.next_retry):
            self._retire(name, entry, generation)
        elif (entry.state == FAILED and entry.restarts < entry.max_restarts
              and not entry.start_inflight and self.clock() >= entry.next_retry):
            entry.restarts += 1
            self._start(name, entry, generation=generation)

    def tick(self) -> dict[str, str]:
        """Probe running services and restart failed ones whose backoff has elapsed.

        Entries are handled concurrently (each is bounded by its own deadlines and
        touches only its own state), so N hung probes cost the slowest one, not
        the sum, and one hung service cannot starve the others' health checks.
        """
        items = [(n, e) for n, e in self._services.items() if not e.tick_inflight]
        if not items:
            return self.states()
        scope = task_runtime.shared().scope()
        pending = []
        budget = 1.0
        for name, entry in items:
            entry.tick_inflight = True
            # Worst bounded path: probe + retire (stop) + a bounded start.
            budget = max(budget, entry.graceful + 2 * entry.hard + max(entry.start_timeout, 0.0) + 1.0)

            def run(n=name, e=entry) -> None:
                try:
                    self._tick_one(n, e)
                except Exception as exc:  # noqa: BLE001 - one entry must never break the tick
                    e.last_error = f"tick failed: {type(exc).__name__}"[:200]

            fin = threading.Event()

            def job(r=run, f=fin, e=entry) -> None:
                try:
                    r()
                finally:
                    e.tick_inflight = False
                    f.set()

            _spawn(f"tick-{name}", job, scope)
            pending.append(fin)
        deadline = time.monotonic() + budget
        for fin in pending:
            # An entry whose service wedges past its budget (e.g. an unbounded
            # start) is skipped by later ticks until it returns; never hold the ticker.
            fin.wait(max(0.0, deadline - time.monotonic()))
        scope.cancel()
        return self.states()

    def stop(self, name: str) -> str:
        """Stop within ``hard`` seconds and report incomplete shutdown as STUCK."""
        entry = self._services[name]
        entry.stop_requested = True
        entry.stop_generation += 1
        finished, error = bounded(entry.service.stop, entry.hard, name=f"stop-{name}")
        if finished and error is None:
            entry.state = STOPPED
            entry.stuck_attempts = 0
            entry.last_error = ""
        else:
            entry.state = STUCK
            entry.last_error = (str(error)[:200] if error is not None
                                else f"stop timed out after {entry.hard:g}s")
        return entry.state

    def stop_all(self) -> dict[str, str]:
        """Stop every service concurrently so total time is the slowest hard
        deadline, not the sum of them (shutdown budget, #692)."""
        names = list(self._services)
        # Workers are daemons; stop() itself is bounded by each entry's hard deadline.
        scope = task_runtime.shared().scope()
        pending = []
        for n in names:
            fin = threading.Event()

            def job(n=n, f=fin) -> None:
                try:
                    self.stop(n)
                finally:
                    f.set()

            _spawn(f"stop-all-{n}", job, scope)
            pending.append(fin)
        for fin in pending:
            fin.wait()
        scope.cancel()
        return self.states()

    def snapshot(self) -> dict:
        """JSON-safe per-service health for diagnostics (see supervisor_health)."""
        import supervisor_health
        return supervisor_health.snapshot(self._services)

    def states(self) -> dict[str, str]:
        return {name: entry.state for name, entry in self._services.items()}
