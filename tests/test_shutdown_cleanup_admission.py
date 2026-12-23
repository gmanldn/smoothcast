"""Ring1: an admitted cleanup must survive cancellation before worker entry."""
from types import SimpleNamespace

import pytest

import shutdown_plan
import task_runtime


class DeferredThread:
    """Model a worker admitted by start(), but not scheduled before join()."""

    def __init__(self, *, target, name, daemon):
        self.target = target
        self.name = name
        self.daemon = daemon
        self.alive = False
        self.waits = []

    def start(self):
        self.alive = True

    def join(self, timeout=None):
        self.waits.append(timeout)

    def is_alive(self):
        return self.alive

    def execute(self):
        assert self.alive
        try:
            self.target()
        finally:
            self.alive = False


@pytest.mark.unit
def test_admitted_shutdown_cleanup_runs_even_after_wait_deadline(monkeypatch):
    runtime = task_runtime.Runtime(limits={"cpu": 1})
    threads = []
    actual_threading = task_runtime.threading

    def create(**kwargs):
        worker = DeferredThread(**kwargs)
        threads.append(worker)
        return worker

    # Preserve the actual runtime admission, cancellation and invocation wrapper;
    # replace only thread scheduling, with no sleeps or timing assumptions.
    monkeypatch.setattr(task_runtime, "threading", SimpleNamespace(
        Thread=create, Event=actual_threading.Event, Lock=actual_threading.Lock))
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    logs, effects = [], []
    plan = shutdown_plan.ShutdownPlan(clock=lambda: 0.0, log=logs.append)
    try:
        assert plan.run("release", lambda: effects.append("released"),
                        deadline=0.1, threaded=True) is False
        assert effects == []
        assert len(threads) == 1 and threads[0].waits == [0.1]
        assert plan.report()["steps"][0]["abandoned"] is True
        assert any("abandoned" in message for message in logs)
        # The caller has stopped waiting and cancelled its scope. The actual
        # runtime wrapper must still invoke cleanup when the worker enters.
        threads[0].execute()
        assert effects == ["released"]
        assert plan.run("release", lambda: effects.append("duplicate"), threaded=True)
        assert len(threads) == 1 and effects == ["released"]
        # The late completion must not rewrite the original missed deadline.
        assert plan.report()["overruns"] == ["release"]
    finally:
        for worker in threads:
            if worker.is_alive():
                worker.execute()
        runtime.shutdown(budget=0)


@pytest.mark.unit
def test_closed_runtime_admission_remains_an_explicit_failure(monkeypatch):
    runtime = task_runtime.Runtime(limits={"cpu": 1})
    runtime.shutdown(budget=0)
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    effects = []
    plan = shutdown_plan.ShutdownPlan()
    assert not plan.run("release", lambda: effects.append("released"), threaded=True)
    assert not effects
    assert plan.report()["steps"][0]["error"] == "RuntimeClosed"
