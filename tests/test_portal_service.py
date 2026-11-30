import portal_service
import supervisor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cast_portal
from cast_portal import PortalController


class FakePortal:
    def __init__(self, alive=True):
        self.thread = type("T", (), {"is_alive": lambda s: alive})()
        self.stopped = 0

    def stop(self):
        self.stopped += 1


def test_start_health_stop_lifecycle_under_the_supervisor():
    made = []
    svc = portal_service.PortalService(lambda: made.append(FakePortal()) or made[-1])
    sup = supervisor.Supervisor()
    sup.add("portal", svc)
    assert sup.start("portal") == "running" and svc.healthy()
    sup.stop_all()
    assert made[0].stopped == 1 and not svc.healthy()


def test_dead_server_thread_is_unhealthy():
    svc = portal_service.PortalService(lambda: FakePortal(alive=False))
    svc.start()
    assert not svc.healthy()


def test_start_failure_is_contained_by_the_supervisor():
    def boom():
        raise OSError("bind failed")
    sup = supervisor.Supervisor()
    sup.add("portal", portal_service.PortalService(boom))
    assert sup.start("portal") == "failed"


def test_portal_status_output_does_not_abort_when_stdout_is_closed():
    with patch("builtins.print", side_effect=BrokenPipeError):
        cast_portal._status_log("SmoothCast web GUI: http://192.168.1.2:8767/")


def test_restart_backoff_doubles_to_a_bound_and_resets_after_recovery():
    now = [10.0]
    policy = portal_service.RestartBackoff(
        initial_seconds=15, max_seconds=40, clock=lambda: now[0])
    assert policy.ready()
    assert policy.failed() == 15
    assert not policy.ready()
    now[0] += 15
    assert policy.ready()
    assert policy.failed() == 30
    now[0] += 30
    assert policy.ready()
    assert policy.failed() == 40
    now[0] += 40
    assert policy.ready()
    policy.recovered()
    assert policy.failed() == 15


def test_unhealthy_portal_is_stopped_and_restart_is_backed_off():
    now = [100.0]
    policy = portal_service.RestartBackoff(clock=lambda: now[0])
    service = Mock()
    service.healthy.return_value = False
    window = SimpleNamespace(
        _closing=False, _portal_ip="192.168.1.2", _portal=object(),
        _portal_service=service, _portal_restart_backoff=policy,
        session=object(), portal_status_label=Mock(),
    )
    session = window.session
    window._stop_portal = Mock(side_effect=lambda: setattr(window, "_portal_service", None))
    with patch("cast_portal.lan_interfaces.select_private_lan_ip", return_value="192.168.1.2"):
        assert PortalController(window)._refresh_portal() is True
    window._stop_portal.assert_called_once_with()
    assert window._portal_service is None
    assert window.session is session
    window.portal_status_label.set_text.assert_called_once_with(
        "The web room is recovering; an active cast is left running."
    )
    assert not policy.ready()
