"""DesktopFailureBridge: rate limiting, GLib guard and hook chaining with fakes (no GTK)."""
from __future__ import annotations

from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import desktop_failure_notice as dfn
from failure_boundary import Notifier, UserFailure


class Rig:
    def __init__(self, alive=True, present_raises=False, schedule_raises=False):
        self.alive = alive
        self.presented, self.logged, self.scheduled = [], [], []
        self.present_raises, self.schedule_raises = present_raises, schedule_raises
        self.t = 0.0
        self.bridge = dfn.DesktopFailureBridge(
            schedule=self._schedule, present=self._present, alive=lambda: self.alive,
            log_glib=lambda *a, **k: self.logged.append((a, k)),
            notifier=Notifier(clock=lambda: self.t))

    def _schedule(self, fn):
        if self.schedule_raises:
            raise RuntimeError("no main loop")
        self.scheduled.append(fn)

    def _present(self, failure):
        if self.present_raises:
            raise RuntimeError("toast broke")
        self.presented.append(failure)

    def run_scheduled(self):
        return [fn() for fn in self.scheduled]


@pytest.mark.parametrize("detail,kind", [
    ("ValueError: secret /home/u/token", "ValueError"), ("os.error:x", "os.error"),
    ("", "Unspecified"), ("has space: x", "Unspecified"), ("1bad: x", "Unspecified"),
    ("A" * 65 + ": x", "Unspecified"), ("A" * 64 + ": x", "A" * 64),
    ("no colon at all", "Unspecified"),
])
def test_copy_details_exposes_only_a_safe_type(detail, kind):
    text = dfn.copy_details(UserFailure("t", (), detail, code="net.x"))
    assert f"Exception type: {kind}\n" in text and "Code: net.x" in text
    assert "secret" not in text and "/home" not in text


def test_report_ignores_none_and_exit_signals():
    r = Rig()
    for exc in (None, KeyboardInterrupt(), SystemExit(1)):
        assert r.bridge.report(exc) is False
    assert r.scheduled == []


def test_report_skips_when_not_alive_and_does_not_consume_budget():
    r = Rig(alive=False)
    assert r.bridge.report(ValueError("x")) is False
    r.alive = True
    assert r.bridge.report(ValueError("x")) is True


def test_report_schedules_and_delivers_once_returning_false():
    r = Rig()
    assert r.bridge.report(ValueError("x")) is True
    assert r.run_scheduled() == [False] and len(r.presented) == 1


def test_report_rate_limits_repeats_then_allows_after_interval():
    r = Rig()
    assert r.bridge.report(ValueError("x")) is True
    assert r.bridge.report(ValueError("x")) is False
    r.t = 31.0
    assert r.bridge.report(ValueError("x")) is True


def test_report_swallows_scheduler_failure():
    assert Rig(schedule_raises=True).bridge.report(ValueError("x")) is False


def test_deliver_skips_when_app_gone_and_swallows_present_error():
    r = Rig()
    r.bridge.report(ValueError("x"))
    r.alive = False
    assert r.run_scheduled() == [False] and r.presented == []
    r2 = Rig(present_raises=True)
    r2.bridge.report(ValueError("x"))
    assert r2.run_scheduled() == [False]


def test_guard_glib_passes_through_and_removes_failing_source():
    r = Rig()
    g = r.bridge.guard_glib(lambda a, b=0: a + b)
    assert g(1, b=2) == 3

    def boom():
        raise OSError("disk")
    assert r.bridge.guard_glib(boom)() is False
    assert len(r.logged) == 1 and r.logged[0][1] == {"exc_info": True}
    assert len(r.scheduled) == 1


def test_guard_glib_survives_broken_logger():
    r = Rig()
    r.bridge._log_glib = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("log"))
    assert r.bridge.guard_glib(lambda: 1 / 0)() is False
    assert len(r.scheduled) == 1


@pytest.fixture
def hooks(monkeypatch):
    prev = {"sys": [], "thread": [], "unr": []}
    monkeypatch.setattr(sys, "excepthook", lambda *a: prev["sys"].append(a))
    monkeypatch.setattr(threading, "excepthook", lambda a: prev["thread"].append(a))
    monkeypatch.setattr(sys, "unraisablehook", lambda a: prev["unr"].append(a))
    return prev


def test_install_hooks_chain_previous_and_report(hooks):
    r = Rig()
    r.bridge.install_hooks()
    exc = ValueError("boom")
    sys.excepthook(ValueError, exc, None)
    assert hooks["sys"] and len(r.scheduled) == 1

    r.t = 100.0
    ta = threading.ExceptHookArgs((RuntimeError, RuntimeError("t"), None, None))
    threading.excepthook(ta)
    assert hooks["thread"] == [ta] and len(r.scheduled) == 2


def test_install_hooks_is_idempotent(hooks):
    r = Rig()
    r.bridge.install_hooks()
    first = sys.excepthook
    r.bridge.install_hooks()
    assert sys.excepthook is first


def test_unraisable_hook_logs_with_traceback_and_reports(hooks):
    class Args:
        exc_value = KeyError("k")
        exc_traceback = None
    r = Rig()
    r.bridge.install_hooks()
    sys.unraisablehook(Args)
    assert hooks["unr"] == [Args] and len(r.scheduled) == 1
    assert r.logged[0][1]["exc_info"][0] is KeyError


def test_unraisable_without_exception_is_ignored(hooks):
    class Args:
        exc_value = None
    r = Rig()
    r.bridge.install_hooks()
    sys.unraisablehook(Args)
    assert r.scheduled == [] and r.logged == []


def test_hooks_report_even_if_previous_hook_raises(monkeypatch):
    def bad(*a):
        raise RuntimeError("prev")
    monkeypatch.setattr(sys, "excepthook", bad)
    r = Rig()
    r.bridge.install_hooks()
    with pytest.raises(RuntimeError):
        sys.excepthook(ValueError, ValueError("v"), None)
    assert len(r.scheduled) == 1
