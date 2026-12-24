"""An app update does not restart SmoothCast under an open web page, but not for ever (#9009).

Fake clock and fakes only: no sleeps, sockets, network, services or GUI.
"""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import media_activity
import portal
import portal_update_runner
import update_admission

TIP = "c" * 40
LIMIT = portal_update_runner.PersistentStageRunner.PAGE_HOLD_LIMIT_S


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())


@pytest.fixture
def logged(monkeypatch):
    import error_log
    lines = []
    monkeypatch.setattr(error_log, "log", lambda message, **kw: lines.append(message))
    return lines


def _runner(clock, page_open, *, busy=lambda: False):
    quits = []
    inner = SimpleNamespace(tip=TIP, check=lambda: None, snapshot=lambda: {"state": "available"})
    runner = portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=busy, bounce=lambda tip: True, quit_app=lambda: quits.append(tip_of()),
        clock=clock, min_uptime=0, page_open=page_open)

    def tip_of():
        return inner.tip

    return runner, inner, quits


def test_an_open_page_defers_the_restart_and_says_why(logged):
    opened = [True]
    runner, _, quits = _runner(Clock(), lambda: opened[0])
    snapshot = runner.check()
    assert quits == []
    assert snapshot["bounce_blocked"] == "page_open"
    assert "open SmoothCast pages" in snapshot["message"]
    assert logged == ["Update bounce deferred: reason=page_open"]
    opened[0] = False
    runner.check()
    assert quits == [TIP]


def test_the_limit_releases_the_restart_even_as_newer_builds_arrive(logged):
    clock = Clock()
    runner, inner, quits = _runner(clock, lambda: True)
    runner.check()
    clock.now += LIMIT - 1
    inner.tip = "d" * 40
    runner.check()
    assert quits == []
    clock.now += 1
    runner.check()
    assert quits == ["d" * 40]
    assert logged.count("Update bounce no longer deferred: reason=page_open_limit") == 1


def test_the_limit_never_restarts_over_a_cast():
    clock, casting = Clock(), [False]
    runner, _, quits = _runner(clock, lambda: True, busy=lambda: casting[0])
    runner.check()
    casting[0] = True
    clock.now += 10 * LIMIT
    runner.check()
    runner.apply()
    assert quits == []


@pytest.mark.parametrize("probe", [lambda: None, lambda: (_ for _ in ()).throw(RuntimeError("x"))])
def test_an_unreadable_page_probe_defers_but_stays_bounded(probe, logged):
    clock = Clock()
    runner, _, quits = _runner(clock, probe)
    runner.check()
    assert quits == []
    clock.now += LIMIT
    runner.check()
    assert quits == [TIP]


def test_a_click_restarts_with_the_page_open():
    runner, _, quits = _runner(Clock(), lambda: True)
    runner.check()
    assert runner.apply()["restarted"] is True
    assert quits == [TIP]


def test_a_click_during_a_cast_restarts_once_the_cast_ends_despite_the_page():
    casting = [True]
    runner, _, quits = _runner(Clock(), lambda: True, busy=lambda: casting[0])
    assert runner.apply()["armed"] is True
    casting[0] = False
    runner.check()
    assert quits == [TIP]


def test_the_room_server_counts_streams_and_recent_status_reads():
    clock = Clock()
    server = SimpleNamespace(clock=clock, _event_lock=threading.Lock(), _event_streams={}, _page_seen=None)
    cls = portal._PortalHTTPServer
    for name in ("acquire_event_stream", "release_event_stream", "note_page", "page_open"):
        setattr(server, name, getattr(cls, name).__get__(server))
    assert server.page_open() is False
    assert server.acquire_event_stream("p") is True
    clock.now += 3600
    assert server.page_open() is True
    server.release_event_stream("p")
    clock.now += 59
    assert server.page_open() is True  # a reload or reconnect gap is not a closed page
    clock.now += 1
    assert server.page_open() is False
    server.note_page()
    assert server.page_open() is True


def test_an_idle_room_screen_counts_as_an_open_page():
    closed = SimpleNamespace(page_open=lambda: False)
    assert portal_update_runner.room_page_open(closed) is False
    closed.screens = SimpleNamespace(snapshot=lambda: [{"state": "idle"}])
    assert portal_update_runner.room_page_open(closed) is True
    assert portal_update_runner.room_page_open(SimpleNamespace()) is True  # unreadable


def test_daemon_wiring_hands_the_room_page_probe_to_the_updater(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(media_activity.shared, "busy", lambda: False)
    opened, wiring = [True], {}
    hosted = SimpleNamespace(host=SimpleNamespace(cfg={}),
                             server=SimpleNamespace(page_open=lambda: opened[0]))

    def build(_cfg, **kw):
        wiring.update(kw)
        return SimpleNamespace()

    portal_update_runner.attach_daemon(hosted, SimpleNamespace(), threading.Event(), {},
                                       root=tmp_path, build=build)
    assert wiring["page_open"]() is True
    opened[0] = False
    assert wiring["page_open"]() is False


def test_a_retried_updater_keeps_the_page_probe(monkeypatch, tmp_path):
    """Construction that fails once must not come back without the page fence."""
    import update_managed
    seen = []
    build = portal_update_runner.build_runner

    def fail(*_args):
        raise OSError("setup modules unavailable")

    monkeypatch.setattr(update_managed, "_load_setup_module", fail)
    probe = object()
    retry = build({}, root=tmp_path, busy=lambda: False, quit_app=lambda: None,
                  idle_only=True, page_open=probe)
    monkeypatch.setattr(portal_update_runner, "build_runner",
                        lambda _cfg, **kw: seen.append(kw["page_open"]) or SimpleNamespace(check=lambda: {}))
    retry.check()
    assert seen == [probe]
