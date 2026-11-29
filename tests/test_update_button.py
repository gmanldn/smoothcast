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
