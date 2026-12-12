"""App-level Supervisor wiring (#2901; refs #692, #2815): hermetic, fake services, injected clock."""
import threading

import app_supervisor
import supervisor as sv
import supervisor_health
import task_runtime


class Fake:
    def __init__(self, ok=True, hang=False):
        self.ok, self.hang, self.stops = ok, hang, 0
        self.gate = threading.Event()

    def healthy(self):
        return self.ok

    def stop(self):
        self.stops += 1
        if self.hang:
            self.gate.wait(5)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


class NoRuntime:
    """A runtime that is already shut down: spawn_daemon refuses."""

    def scope(self):
        return task_runtime.Scope()

    def spawn_daemon(self, *a, **k):
        return None


def make(**kw):
    clock = Clock()
    kw.setdefault("runtime", NoRuntime)  # no background ticker: tick by hand
    return app_supervisor.AppSupervision(
        supervisor=sv.Supervisor(clock=clock, backoff_base=1.0), **kw), clock


def test_one_supervisor_per_window_and_adopt_marks_running():
    w = type("W", (), {})()
    assert app_supervisor.of(w) is app_supervisor.of(w)
    app = app_supervisor.of(w, runtime=NoRuntime)
    app.adopt("portal", Fake())
    assert app.supervisor.states() == {"portal": sv.RUNNING}


def test_unhealthy_adopted_service_is_retired_and_reported():
    app, clock = make()
    svc = Fake(ok=False)
    app.adopt("portal", svc)
    assert app.tick() == {"portal": sv.FAILED}
    assert svc.stops == 1
    assert supervisor_health.snapshot(app.supervisor._services)["services"]["portal"]["state"] == "failed"


def test_failed_service_without_restart_hook_exhausts_and_is_reported():
    app, clock = make()
    app.adopt("mesh", Fake(ok=False))
    for _ in range(12):
        clock.t += 100
        app.tick()
    row = app.supervisor.snapshot()["services"]["mesh"]
    assert row["exhausted"] is True
    assert "mesh" in app.supervisor.snapshot()["problems"]


def test_restart_hook_recovers_service():
    app, clock = make()
    svc = Fake(ok=False)
    app.adopt("portal", svc, restart=lambda: setattr(svc, "ok", True))
    app.tick()
    clock.t += 100
    assert app.tick() == {"portal": sv.RUNNING}


def test_released_service_is_never_probed_or_restarted():
    app, clock = make()
    svc = Fake(ok=False)
    app.adopt("portal", svc)
    app.release("portal")
    clock.t += 100
    assert app.tick() == {}
    assert svc.stops == 0


def test_shutdown_stops_services_after_task_runtime_shutdown():
    runtime = task_runtime.Runtime()
    app = app_supervisor.AppSupervision(runtime=lambda: runtime, period=0.05)
    a, b = Fake(), Fake()
    app.adopt("portal", a)
    app.adopt("mesh", b)
    runtime.shutdown(budget=0.5)
    states = app.shutdown()
    assert states == {"portal": sv.STOPPED, "mesh": sv.STOPPED}
    assert (a.stops, b.stops) == (1, 1)
    app.adopt("late", Fake())          # closed: nothing new is adopted
    assert "late" not in app.supervisor.states()


def test_hung_service_does_not_hold_shutdown_past_its_hard_deadline():
    app, _ = make()
    hung = Fake(hang=True)
    app.supervisor.add("portal", app_supervisor._Adopted(hung, None), hard=0.2)
    app.supervisor._services["portal"].state = sv.RUNNING
    assert app.shutdown() == {"portal": sv.STUCK}
    hung.gate.set()


def test_ticker_runs_on_task_runtime_and_stops_at_shutdown():
    runtime = task_runtime.Runtime()
    app = app_supervisor.AppSupervision(runtime=lambda: runtime, period=0.05)
    svc = Fake(ok=False)
    app.adopt("portal", svc)
    assert runtime.daemon_count >= 1
    for _ in range(100):
        if svc.stops:
            break
        threading.Event().wait(0.05)
    assert svc.stops >= 1
    app.shutdown()
    runtime.shutdown(budget=1.0)


def test_adopt_never_raises_into_service_start():
    class Boom:
        def __getattr__(self, name):
            raise RuntimeError("x")

    app_supervisor.adopt(Boom(), "portal", Fake())
    app_supervisor.release(object(), "portal")
    assert app_supervisor.shutdown(object()) == {}


def test_service_recovered_by_its_owner_returns_to_running_not_exhausted():
    app, clock = make()
    svc = Fake(ok=False)
    app.adopt("mesh", svc)               # no restart hook: the window recovers it
    assert app.tick() == {"mesh": sv.FAILED}
    svc.ok = True                        # the window's watchdog brought it back
    clock.t += 100
    assert app.tick() == {"mesh": sv.RUNNING}
    row = app.supervisor.snapshot()["services"]["mesh"]
    assert row["exhausted"] is False and app.supervisor.snapshot()["problems"] == []
