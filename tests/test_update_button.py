import pytest

pytest.importorskip("gi")
import update_button as ub


def test_check_cadence_and_labels():
    assert ub.should_check("idle", 0, 1000) and not ub.should_check("idle", 900, 1000)
    assert not ub.should_check("updating", 0, 10_000) and not ub.should_check("restarting", 0, 10_000)
    assert ub.label_for("available") == "Update and restart" and ub.label_for("current") == "Check for updates"
    assert ub.label_for("restarting") == "Restarting…"
    assert ub.label_for("blocked") == "Retry update check" and ub.should_check("blocked", 0, 1000)
    assert ub.label_for("waiting") == "Check update status" and ub.should_check("waiting", 0, 1000)


def test_failed_update_is_visible():
    assert ub.label_for("failed") == "Retry update check"
    assert ub.should_check("failed", 0, 1000)


def test_manual_check_is_accessible_in_all_settled_states():
    for state in ("idle", "current", "blocked", "failed", "waiting", "available"):
        assert ub.label_for(state)
    assert ub.should_check("idle", float("-inf"), 0)
    assert ub.label_for("checking") == "Checking…"


def test_pending_apply_disables_refresh_and_duplicate_clicks(monkeypatch):
    from types import SimpleNamespace

    queued = []
    button = SimpleNamespace(set_sensitive=lambda value: setattr(button, "sensitive", value),
                             set_label=lambda value: setattr(button, "label", value),
                             set_visible=lambda value: None,
                             set_tooltip_text=lambda value: None)
    runner = SimpleNamespace(snapshot=lambda: {"state": "available", "message": "ready"},
                             apply=lambda **kwargs: {"ok": False, "message": "retry"})
    ui = ub.UpdateButton.__new__(ub.UpdateButton)
    ui._window = SimpleNamespace(update_runner=runner)
    ui.button, ui._pending, ui._last = button, False, float("-inf")
    runtime = SimpleNamespace(scope=lambda: object(),
                              submit=lambda *args: queued.append(args) or object())
    monkeypatch.setattr(ub.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(ub.GLib, "idle_add", lambda fn, *args: fn(*args))

    ui._clicked()
    assert ui._pending and not button.sensitive and len(queued) == 1
    ui.refresh()
    ui._clicked()
    assert len(queued) == 1 and not button.sensitive
    work, complete = queued[0][2:]
    complete(work(None), None)
    assert not ui._pending and button.sensitive
    assert button.label == "Update and restart"


def test_automatic_check_is_single_flight_until_completion(monkeypatch):
    from types import SimpleNamespace

    queued = []
    button = SimpleNamespace(set_sensitive=lambda value: setattr(button, "sensitive", value),
                             set_label=lambda value: setattr(button, "label", value),
                             set_visible=lambda value: None,
                             set_tooltip_text=lambda value: None)
    runner = SimpleNamespace(snapshot=lambda: {"state": "idle", "message": "idle"},
                             check=lambda: {"state": "idle"})
    ui = ub.UpdateButton.__new__(ub.UpdateButton)
    ui._window = SimpleNamespace(update_runner=runner)
    ui.button, ui._pending, ui._last = button, False, float("-inf")
    runtime = SimpleNamespace(scope=lambda: object(),
                              submit=lambda *args: queued.append(args) or object())
    monkeypatch.setattr(ub.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(ub.GLib, "idle_add", lambda fn, *args: fn(*args))

    ui.refresh()
    ui.refresh()
    ui._clicked()
    assert ui._pending and len(queued) == 1 and not button.sensitive
    work, complete = queued[0][2:]
    complete(work(None), None)
    assert not ui._pending and button.sensitive
    assert len(queued) == 1
