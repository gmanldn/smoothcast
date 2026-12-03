"""app_supervisor edge paths: failing tick, release/shutdown without supervision."""
import app_supervisor
import supervisor as sv
from test_app_supervisor import Fake, make


def test_tick_swallows_supervisor_errors_and_reports_states():
    app, _ = make()
    app.adopt("portal", Fake())

    def boom():
        raise RuntimeError("tick broke")
    app.supervisor.tick = boom
    assert app.tick() == {"portal": sv.RUNNING}


def test_release_and_shutdown_without_supervision_are_noops():
    window = type("W", (), {})()
    assert app_supervisor.release(window, "portal") is None
    assert app_supervisor.shutdown(window) == {}
    assert not hasattr(window, app_supervisor._ATTR)


def test_release_forgets_adopted_service_and_shutdown_stops_the_rest():
    window = type("W", (), {})()
    app = app_supervisor.of(window, runtime=lambda: __import__("test_app_supervisor").NoRuntime())
    a, b = Fake(), Fake()
    app.adopt("a", a)
    app.adopt("b", b)
    app_supervisor.release(window, "a")
    assert "a" not in app.supervisor.states()
    app_supervisor.shutdown(window)
    assert a.stops == 0 and b.stops == 1
    app.adopt("late", Fake())                 # closed: ignored
    assert "late" not in app.supervisor.states()
