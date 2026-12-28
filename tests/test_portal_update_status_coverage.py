"""Extra branch coverage for the plain-words update status (#2285); no I/O."""
from __future__ import annotations

from concurrent.futures import Future
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_update_status as pus


@pytest.mark.parametrize("state", list(pus._STATES))
def test_every_state_maps_to_its_table_row(state):
    out = pus.home_status({"state": state}, can_start=True)
    headline, tone, action = pus._STATES[state]
    assert (out["state"], out["tone"], out["action"]) == (state, tone, action)
    assert out["busy"] is (tone == "busy")
    if state != "available":
        assert out["headline"] == headline


@pytest.mark.parametrize("snap", [None, [], "x", 5, {}, {"state": None}, {"state": 3},
                                  {"state": "bogus"}, {"state": ["idle"]}])
def test_unknown_or_malformed_snapshots_read_as_idle(snap):
    out = pus.home_status(snap, can_start=True)
    assert out["state"] == "idle" and out["action"] == "check" and out["action_label"] == "Check for updates"
    assert out["detail"] == "" and out["restarts"] is False


def test_available_headline_uses_candidate_label_then_target_version():
    assert pus.home_status({"state": "available", "candidate_label": "1.2.3",
                            "target_version": "9"}, can_start=True)["headline"] == "Update 1.2.3 is ready"
    assert pus.home_status({"state": "available", "target_version": "  4.5 "},
                           can_start=True)["headline"] == "Update 4.5 is ready"
    assert pus.home_status({"state": "available", "candidate_label": "   "},
                           can_start=True)["headline"] == "An update is ready"
    # a label on a non-available state never rewrites the headline
    assert pus.home_status({"state": "current", "candidate_label": "1.0"},
                           can_start=True)["headline"] == "SmoothCast is up to date"


@pytest.mark.parametrize("scope,action,label,restarts", [
    # #1976: a determined no-restart scope is applied silently, so the page offers
    # no control at all. "core" and unknown keep today's actionable "update".
    ("none", None, "", False),
    ("controls", "update", "Install update and restart controls", True),
    (None, "update", "Install update and restart controls", True),
    ("", "update", "Install update and restart controls", True),
])
def test_install_action_wording_depends_on_restart_scope(scope, action, label, restarts):
    snap = {"state": "available", "restart_scope": scope}
    out = pus.home_status(snap, can_start=True)
    assert (out["action"], out["action_label"], out["restarts"]) == (action, label, restarts)


def test_restart_flag_only_for_states_that_restart():
    for state in ("updating", "restarting"):
        assert pus.home_status({"state": state}, can_start=True)["restarts"] is True
    for state in ("idle", "current", "failed", "blocked", "checking", "waiting"):
        assert pus.home_status({"state": state}, can_start=True)["restarts"] is False
    assert pus.home_status({"state": "updating", "restart_scope": "none"}, can_start=True)["restarts"] is False


@pytest.mark.parametrize("state", list(pus._STATES))
def test_viewer_without_permission_gets_no_action(state):
    out = pus.home_status({"state": state}, can_start=False)
    assert out["action"] is None and out["action_label"] == ""


def test_detail_is_cleaned_truncated_and_not_a_repeat_of_the_headline():
    out = pus.home_status({"state": "failed", "message": "  disk \n  full\t now "}, can_start=True)
    assert out["detail"] == "disk full now"
    long = pus.home_status({"state": "failed", "message": "x" * 500}, can_start=True)["detail"]
    assert len(long) == 240
    assert pus.home_status({"state": "failed", "message": 7}, can_start=True)["detail"] == ""
    for echo in ("Update did not finish", "update did not finish.", "UPDATE DID NOT FINISH…  "):
        assert pus.home_status({"state": "failed", "message": echo}, can_start=True)["detail"] == ""
    assert pus.home_status({"state": "failed", "message": ""}, can_start=True)["detail"] == ""


def test_same_words_and_clean_helpers():
    assert pus._same_words("Hello…", "hello") is True
    assert pus._same_words("", "") is False
    assert pus._same_words("a", "b") is False
    assert pus._clean(None) == "" and pus._clean("  a  b ") == "a b" and pus._clean("abcdef", 3) == "abc"


class _Runtime:
    def __init__(self, result):
        self.result, self.submitted = result, []

    def scope(self, deadline=None):
        return ("scope", deadline)

    def submit(self, work_class, scope, fn):
        self.submitted.append((work_class, scope, fn))
        return self.result


def _patch_runtime(monkeypatch, runtime):
    import task_runtime
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)


@pytest.mark.parametrize("state", ["checking", "updating", "restarting", "blocked", "unavailable", None, ""])
def test_start_first_check_skips_busy_or_blocked_states(monkeypatch, state):
    rt = _Runtime(object())
    _patch_runtime(monkeypatch, rt)
    assert pus.start_first_check(SimpleNamespace(check=lambda: None), {"state": state}) is False
    assert rt.submitted == []


def test_start_first_check_submits_a_bounded_update_job_that_runs_check(monkeypatch):
    rt = _Runtime(object())
    _patch_runtime(monkeypatch, rt)
    calls = []
    runner = SimpleNamespace(check=lambda: calls.append("check"))
    assert pus.start_first_check(runner, {"state": "idle"}) is True
    work_class, scope, fn = rt.submitted[0]
    assert (work_class, scope) == ("update", ("scope", 120.0)) and calls == []
    fn(None)
    assert calls == ["check"]


def test_start_first_check_reports_refused_submission(monkeypatch):
    _patch_runtime(monkeypatch, _Runtime(None))
    assert pus.start_first_check(SimpleNamespace(check=lambda: None), {"state": "idle"}) is False


def test_repeated_status_polls_keep_one_update_job(monkeypatch):
    future = Future()
    rt = _Runtime(future)
    _patch_runtime(monkeypatch, rt)
    runner = SimpleNamespace(check=lambda: None)
    assert pus.start_first_check(runner, {"state": "idle"}) is True
    for _ in range(100):
        assert pus.start_first_check(runner, {"state": "idle"}) is False
    assert len(rt.submitted) == 1
    assert rt.submitted[0][:2] == ("update", ("scope", 120.0))
