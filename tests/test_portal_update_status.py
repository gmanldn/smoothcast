"""Home-screen update status wording and safe actions (#2285)."""
from __future__ import annotations

import portal_update_status as pus

STATES = ("idle", "checking", "current", "available", "waiting", "updating", "restarting",
          "failed", "blocked")


def test_every_runner_state_has_words_and_at_most_one_safe_action():
    for state in STATES:
        block = pus.home_status({"state": state, "message": "x"}, can_start=True)
        assert block["state"] == state and block["headline"] and block["tone"]
        assert block["action"] in (None, "check", "update")
        assert bool(block["action"]) == bool(block["action_label"])


def test_downloaded_is_never_described_as_an_update_running():
    for state in ("waiting", "available"):
        block = pus.home_status({"state": state}, can_start=True)
        assert "Installing" not in block["headline"] and block["state"] == state
    assert pus.home_status({"state": "waiting"}, can_start=True)["action"] is None


def test_only_the_host_gets_an_action_everyone_gets_the_status():
    snap = {"state": "available", "message": "2 newer changes ready to install."}
    host = pus.home_status(snap, can_start=True)
    guest = pus.home_status(snap, can_start=False)
    assert host["action"] == "update" and "restart" in host["action_label"].lower()
    assert guest["action"] is None and guest["action_label"] == ""
    assert guest["headline"] == host["headline"] and guest["detail"] == host["detail"]


def test_restart_is_mentioned_only_when_one_is_needed():
    none = pus.home_status({"state": "available", "restart_scope": "none"}, can_start=True)
    core = pus.home_status({"state": "available", "restart_scope": "core"}, can_start=True)
    unknown = pus.home_status({"state": "available"}, can_start=True)
    assert none["restarts"] is False and none["action_label"] == "Install update"
    assert core["restarts"] is True and unknown["restarts"] is True
    assert pus.home_status({"state": "current"}, can_start=True)["restarts"] is False


def test_candidate_identity_is_shown_and_untrusted_text_is_bounded():
    block = pus.home_status({"state": "available", "candidate_label": "v2.9.4+gabc123",
                             "message": "a\n" + "b" * 1000}, can_start=True)
    assert block["headline"] == "Update v2.9.4+gabc123 is ready"
    assert "\n" not in block["detail"] and len(block["detail"]) <= 240


def test_garbage_snapshots_degrade_to_unknown_instead_of_raising():
    for bad in (None, "x", 3, {}, {"state": "exploded"}, {"state": ["x"]}):
        block = pus.home_status(bad, can_start=True)
        assert block["state"] == "idle" and block["action"] == "check"
