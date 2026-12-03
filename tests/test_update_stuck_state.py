"""A click on Update must never be a silent no-op, and no state may disable it for good (#711)."""
from types import SimpleNamespace

import pytest

import update_action as ua

pytest.importorskip("gi")
import update_button as ub  # noqa: E402


def _runner(git):
    return ua.UpdateRunner(".", git=git)


def _boom(*_a, **_k):
    raise RuntimeError("unexpected")


def test_check_exception_does_not_leave_checking_state():
    r = _runner(_boom)
    assert r.check()["state"] == "failed"
    assert r.check()["state"] == "failed"  # a second click runs again instead of being refused


def test_apply_exception_does_not_leave_updating_state():
    r = _runner(lambda *a, **k: "true")
    r.state = "available"
    r._busy = _boom
    out = r.apply()
    assert out["ok"] is False and r.snapshot()["state"] == "failed"


def test_bounce_exception_does_not_leave_restarting_state():
    r = ua.UpdateRunner(".", git=lambda *a, **k: "ok", bounce=_boom)
    r.state = "available"
    assert r.apply()["ok"] is False and r.snapshot()["state"] == "failed"


@pytest.mark.parametrize("state", ["checking", "updating", "restarting"])
def test_stale_transient_state_expires(state, monkeypatch):
    r = _runner(lambda *a, **k: None)
    r._set(state, "busy")
    assert r.snapshot()["state"] == state
    now = ua.time.monotonic()
    monkeypatch.setattr(ua.time, "monotonic", lambda: now + ua.STATE_DEADLINES[state] + 1)
    snap = r.snapshot()
    assert snap["state"] == "failed" and snap["message"] == ua.STALE_MESSAGES[state]


def test_stale_checking_state_allows_new_check(monkeypatch):
    r = _runner(lambda *a, **k: None)
    r._set("checking", "stuck")
    now = ua.time.monotonic()
    monkeypatch.setattr(ua.time, "monotonic", lambda: now + 1000)
    assert r.check()["state"] != "checking"


class _Btn:
    def __init__(self):
        self.label = self.tooltip = None
        self.sensitive = True

    def set_sensitive(self, v): self.sensitive = v
    def set_label(self, v): self.label = v
    def set_visible(self, v): pass
    def set_tooltip_text(self, v): self.tooltip = v


def _ui(monkeypatch, runner, submit):
    dialogs = []

    class Alert:
        def __init__(self, **kw):
            self.kw = kw
            dialogs.append(self)

        def choose(self, *_a): pass

    ui = ub.UpdateButton.__new__(ub.UpdateButton)
    ui._window = SimpleNamespace(update_runner=runner)
    ui.button, ui._pending, ui._last = _Btn(), False, float("-inf")
    rt = SimpleNamespace(scope=lambda deadline=None: object(), submit=submit)
    monkeypatch.setattr(ub.task_runtime, "shared", lambda: rt)
    monkeypatch.setattr(ub.Gtk, "AlertDialog", Alert)
    return ui, dialogs


def _snap(state, message="msg"):
    return {"state": state, "message": message, "target_version": None}


def test_click_while_busy_explains_instead_of_silence(monkeypatch):
    runner = SimpleNamespace(snapshot=lambda: _snap("checking", "Checking for updates…"))
    ui, dialogs = _ui(monkeypatch, runner, lambda *a: object())
    ui._clicked()
    assert len(dialogs) == 1 and "Checking" in dialogs[0].kw["detail"]


def test_click_without_runner_gives_feedback(monkeypatch):
    ui, dialogs = _ui(monkeypatch, None, lambda *a: object())
    ui._clicked()
    assert len(dialogs) == 1


def test_manual_check_that_finds_blocked_checkout_shows_reason(monkeypatch):
    msg = "This checkout has local changes, so it was left alone."
    runner = SimpleNamespace(snapshot=lambda: _snap("blocked", msg))

    def submit(_cls, _scope, fn, done):
        done(fn(None), None)
        return object()

    runner.check = lambda: runner.snapshot()
    ui, dialogs = _ui(monkeypatch, runner, submit)
    ui._clicked()
    assert not ui._pending and len(dialogs) == 1 and dialogs[0].kw["detail"] == msg


def test_automatic_check_stays_quiet(monkeypatch):
    runner = SimpleNamespace(snapshot=lambda: _snap("current"), check=lambda: None)
    ui, dialogs = _ui(monkeypatch, runner, lambda _c, _s, fn, done: done(fn(None), None) or object())
    ui._start_check(runner)
    assert not dialogs and not ui._pending


def test_lost_completion_is_recovered_by_watchdog(monkeypatch):
    runner = SimpleNamespace(snapshot=lambda: _snap("current"), check=lambda: None)
    queued = []
    ui, dialogs = _ui(monkeypatch, runner, lambda *a: queued.append(a) or object())
    ui._clicked()
    assert ui._pending and len(queued) == 1  # completion callback never fires
    now = ub.time.monotonic()
    monkeypatch.setattr(ub.time, "monotonic", lambda: now + ub.CHECK_DEADLINE_S + 1)
    ui.refresh()
    assert not ui._pending and dialogs
    stale = queued[0][3]
    ui._clicked()  # retry starts a fresh check
    assert ui._pending and len(queued) == 2
    stale(None, None)  # a late completion of the abandoned task is ignored
    assert ui._pending


def test_lost_apply_completion_is_recovered_by_click(monkeypatch):
    runner = SimpleNamespace(snapshot=lambda: _snap("available"), apply=lambda **k: None)
    queued = []
    ui, dialogs = _ui(monkeypatch, runner, lambda *a: queued.append(a) or object())
    ui._apply(runner, False)
    now = ub.time.monotonic()
    monkeypatch.setattr(ub.time, "monotonic", lambda: now + ub.APPLY_DEADLINE_S + 1)
    ui._clicked()
    assert dialogs and len(queued) == 2  # abandoned, then a fresh check ran (not wedged)


def test_failed_apply_is_announced(monkeypatch):
    runner = SimpleNamespace(snapshot=lambda: _snap("failed"), apply=lambda **k: {"ok": False, "message": "nope"})
    ui, dialogs = _ui(monkeypatch, runner,
                      lambda _c, _s, fn, done: done(fn(None), None) or object())
    ui._apply(runner, False)
    assert not ui._pending and dialogs[-1].kw["detail"] == "nope"
