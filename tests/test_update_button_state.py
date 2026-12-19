"""Fake-clock tests for the shared update-button state and auto policy (#3021, #3003)."""
import pytest

from update_button_state import (AUTO_APPLY_S, IDLE_RESTART_S, REMIND_EVERY_S, STATES,
                                 AutoPolicy, button_state)

H = 3600.0


def snap(state="available", scope="none", tip="abc", **extra):
    return {"state": state, "restart_scope": scope, "tip": tip, **extra}


@pytest.mark.parametrize("snapshot,expected", [
    (None, "current"), ({}, "current"), (snap("idle"), "current"), (snap("current"), "current"),
    (snap("checking"), "checking"), (snap("available", downloaded=False), "available"),
    (snap("waiting"), "downloading"), (snap("available", downloading=True), "downloading"),
    (snap("available"), "ready"), (snap("available", scope="core"), "restart_needed"),
    (snap("available", scope=None), "restart_needed"), (snap("updating"), "applying"),
    (snap("failed", message="Disk full."), "failed"), (snap("blocked"), "failed"),
    ({"state": "bogus"}, "current"),
])
def test_state_mapping(snapshot, expected):
    view = button_state(snapshot)
    assert view.state == expected and view.state in STATES
    assert view.orange == (expected in ("ready", "restart_needed"))


def test_failed_has_reason_and_retry():
    view = button_state(snap("failed", message="  Disk\nfull. " + "x" * 500))
    assert view.can_retry and view.reason.startswith("Disk full.") and len(view.reason) <= 160
    assert button_state(snap("failed")).reason  # never an empty reason


def test_auto_apply_after_30s_not_before():
    p, v = AutoPolicy(), button_state(snap())
    assert p.step(v, False, 100.0) is None
    assert p.step(v, False, 100.0 + AUTO_APPLY_S - 0.1) is None
    assert p.step(v, False, 100.0 + AUTO_APPLY_S) == "apply"


def test_click_cancels_auto_apply():
    p, v = AutoPolicy(), button_state(snap())
    p.step(v, False, 0.0)
    p.user_clicked()
    assert p.step(v, False, 60.0) is None


def test_state_change_resets_timer():
    p = AutoPolicy()
    p.step(button_state(snap(tip="a")), False, 0.0)
    assert p.step(button_state(snap(tip="b")), False, 29.0) is None  # new candidate, new 30 s
    assert p.step(button_state(snap(tip="b")), False, 58.9) is None
    assert p.step(button_state(snap(tip="b")), False, 59.0) == "apply"


def test_cancel_cleared_by_new_candidate():
    p = AutoPolicy()
    p.step(button_state(snap(tip="a")), False, 0.0)
    p.user_clicked()
    p.step(button_state(snap(tip="b")), False, 1.0)
    assert p.step(button_state(snap(tip="b")), False, 40.0) == "apply"


def test_never_applies_during_playback_then_fires_when_idle():
    p, v = AutoPolicy(), button_state(snap())
    p.step(v, True, 0.0)
    assert p.step(v, True, 500.0) is None
    assert p.step(v, False, 501.0) == "apply"


def test_restart_needed_notifies_once_then_rate_limited():
    p, v = AutoPolicy(), button_state(snap(scope="core"))
    assert p.step(v, False, 0.0) == "notify"
    for t in (1.0, 60.0, REMIND_EVERY_S - 1):
        assert p.step(v, False, t) is None
    assert p.step(v, False, REMIND_EVERY_S) == "notify"


def test_restart_needed_never_applies_without_24h_idle():
    p, v = AutoPolicy(), button_state(snap(scope="core"))
    actions = [p.step(v, False, t) for t in (0.0, 31.0, 10 * H, IDLE_RESTART_S - 1)]
    assert "apply" not in actions and "restart" not in actions


def test_idle_restart_after_24h_once():
    p, v = AutoPolicy(), button_state(snap(scope="core"))
    p.step(v, False, 0.0)
    assert p.step(v, False, IDLE_RESTART_S) == "restart"
    assert p.step(v, False, IDLE_RESTART_S + 1) is None  # once only
    assert p.step(v, False, 3 * IDLE_RESTART_S) is None


def test_playback_resets_idle_clock():
    p, v = AutoPolicy(), button_state(snap(scope="core"))
    p.step(v, False, 0.0)
    p.step(v, True, 20 * H)            # played at hour 20
    assert p.step(v, False, 21 * H) != "restart"
    assert p.step(v, False, 21 * H + IDLE_RESTART_S - 1) != "restart"
    assert p.step(v, False, 21 * H + IDLE_RESTART_S) == "restart"


def test_no_restart_during_playback_even_after_24h():
    p, v = AutoPolicy(), button_state(snap(scope="core"))
    p.step(v, False, 0.0)
    assert p.step(v, True, 48 * H) is None


def test_click_cancels_idle_restart_auto():
    p, v = AutoPolicy(), button_state(snap(scope="core"))
    p.step(v, False, 0.0)
    p.user_clicked()
    assert p.step(v, False, 2 * IDLE_RESTART_S) is None
