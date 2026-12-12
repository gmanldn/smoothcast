"""The one app-level Supervisor (ARCH-04, #2901; #692, #2815). GTK-free, clock-injected.

The window keeps starting its services exactly as before; each one is *adopted*
here so the supervisor probes it on a bounded schedule, reports it in diagnostics
(``supervisor_health``) and stops it through the supervisor at shutdown.
Services the window stops on purpose are *released* so they are never probed or
restarted behind its back. Restarts stay with the window's own watchdogs unless
an adopter passes a ``restart`` callable.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

import supervisor as sv
import task_runtime

TICK_SECONDS = 5.0
_ATTR = "_app_supervision"
_guard = threading.Lock()


class _Adopted:
    """Adapter: the owner started the service; a restart is delegated to the owner."""

    def __init__(self, service: Any, restart: Callable[[], None] | None) -> None:
        self._service, self._restart = service, restart

    def start(self) -> None:
        if self._restart is None:
            # The window's own watchdog may already have recovered it; adopt that.
            if self.healthy():
                return
            raise RuntimeError("restart is owned by the window")
        self._restart()

    def healthy(self) -> bool:
        return bool(self._service.healthy())

    def stop(self) -> None:
        self._service.stop()


class AppSupervision:
    def __init__(self, *, period: float = TICK_SECONDS, supervisor: sv.Supervisor | None = None,
                 runtime: Callable[[], task_runtime.Runtime] = task_runtime.shared) -> None:
        self.supervisor = supervisor or sv.Supervisor()
        self.period = max(0.05, float(period))
        self._runtime = runtime
        self._scope: task_runtime.Scope | None = None
        self._closed = False
        self._lock = threading.Lock()

    def adopt(self, name: str, service: Any, *, restart: Callable[[], None] | None = None) -> None:
        with self._lock:
            if self._closed:
                return
            self.supervisor.adopt(name, _Adopted(service, restart))
            self._ensure_ticking()

    def release(self, name: str) -> None:
        self.supervisor.forget(name)

    def _ensure_ticking(self) -> None:
        if self._scope is not None:
            return
        scope = self._runtime().scope()
        if self._runtime().spawn_daemon("app-supervisor-tick", scope, self._loop,
                                        thread_name="smoothcast-supervisor") is None:
            scope.cancel()
            return
        self._scope = scope

    def _loop(self, scope: task_runtime.Scope) -> None:
        while not scope.wait(self.period):
            self.tick()

    def tick(self) -> dict[str, str]:
        try:
            return self.supervisor.tick()
        except Exception:  # noqa: BLE001 - supervision must never take the app down
            return self.supervisor.states()

    def shutdown(self) -> dict[str, str]:
        """Stop the ticker, then every adopted service; works after runtime shutdown (#2780)."""
        with self._lock:
            self._closed = True
            scope, self._scope = self._scope, None
        if scope is not None:
            scope.cancel()
        return self.supervisor.stop_all()


def of(window: object, **kwargs: Any) -> AppSupervision:
    """The window's single AppSupervision, created on first use."""
    with _guard:
        current = getattr(window, _ATTR, None)
        if current is None:
            current = AppSupervision(**kwargs)
            setattr(window, _ATTR, current)
        return current


def adopt(window: object, name: str, service: Any, **kwargs: Any) -> None:
    try:
        of(window).adopt(name, service, **kwargs)
    except Exception as exc:  # noqa: BLE001 - supervision is additive; never break a service start
        import error_log
        error_log.log(f"app supervision adopt failed: {type(exc).__name__}", code="runtime.supervisor")


def release(window: object, name: str) -> None:
    current = getattr(window, _ATTR, None)
    if current is not None:
        current.release(name)


def shutdown(window: object) -> dict[str, str]:
    current = getattr(window, _ATTR, None)
    return current.shutdown() if current is not None else {}
