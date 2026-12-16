"""Offline contracts for identity polling and fast-gate registration (#7440)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import fast_gate
import integration_queue as q

SHA = "a" * 40


@pytest.mark.parametrize("states,budget,expected_times,expected_result", [
    (("pass",), 90, (0,), "pass"),
    (("fail",), 90, (0,), "fail"),
    (("pending",), 0, (0,), "pending"),
    (("pending", "pass"), 90, (0, 2), "pass"),
    (("pending", "pending", "pass"), 90, (0, 2, 4), "pass"),
    (("pending", "pending", "pending", "fail"), 90, (0, 2, 4, 7), "fail"),
    (("pending", "pending"), 0.25, (0, 0.25), "pending"),
    (("pending", "pending", "pending"), 3, (0, 2, 3), "pending"),
])
def test_identity_poll_contract(monkeypatch, states, budget, expected_times, expected_result):
    now = 0.0
    reads, advisory = [], []
    responses = iter(states)

    def observe(sha):
        assert sha == SHA
        reads.append(now)
        return next(responses)  # unexpected extra polls fail rather than silently repeat

    def sleep(seconds):
        nonlocal now
        assert 0 < seconds <= budget - now
        now += seconds

    monkeypatch.setattr(q, "hosted_identity_state", observe)
    result = q.await_identity(SHA, budget, lambda: advisory.append(now),
                              clock=lambda: now, sleep=sleep)
    assert result == expected_result
    assert reads == list(expected_times)
    assert next(responses, None) is None
    assert advisory == ([0] if states[0] == "pending" and budget > 0 else [])


def test_historical_early_warning_guards_remain_registered():
    guards = fast_gate.EARLY_WARNING_TESTS
    assert len(guards) == len(set(guards)) <= fast_gate.MAX_EARLY_WARNING_TESTS
    assert {"tests/test_ring1_identity_contract.py", "tests/test_store.py",
            "tests/test_module_import_graph.py", "tests/test_no_raw_replace.py",
            "tests/test_request_path_file_openers_ratchet.py",
            "tests/test_managed_fetch.py"} <= set(guards)


def test_visual_approval_notice_is_durable_and_bound_to_head_and_digest(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(q, "gh", lambda *args: calls.append(args))
    path = tmp_path / "notices.json"
    reason = "visual acceptance oracle changed; owner approval required: " + "d" * 64
    q.visual_approval_notice(42, SHA, reason, path=path)
    q.visual_approval_notice(42, SHA, reason, path=path)
    assert len(calls) == 1
    assert calls[0][:4] == ("pr", "comment", "42", "--body")
    assert SHA in calls[0][4] and reason in calls[0][4]
    assert "does not grant approval" in calls[0][4]
    assert q.conflicts_load(path) == {"42": {"head": SHA, "reason": reason}}
    q.visual_approval_notice(42, "b" * 40, reason, path=path)
    changed = reason[:-64] + "e" * 64
    q.visual_approval_notice(42, "b" * 40, changed, path=path)
    assert len(calls) == 3
    assert q.conflicts_load(path) == {"42": {"head": "b" * 40, "reason": changed}}


def test_visual_approval_notice_retries_failed_delivery(tmp_path, monkeypatch):
    calls = []
    path = tmp_path / "notices.json"
    reason = "invalid coordinator visual approval configuration"

    def post(*args):
        calls.append(args)
        if len(calls) == 1:
            raise q.Refused("temporary GitHub failure")

    monkeypatch.setattr(q, "gh", post)
    q.visual_approval_notice(42, SHA, reason, path=path)
    assert not path.exists()
    q.visual_approval_notice(42, SHA, reason, path=path)
    q.visual_approval_notice(42, SHA, reason, path=path)
    assert len(calls) == 2
    assert q.conflicts_load(path)["42"]["reason"] == reason


@pytest.mark.parametrize("apply", [False, True])
def test_visual_approval_refusal_notifies_only_live_coordinator(monkeypatch, apply):
    reason = "visual acceptance oracle changed; owner approval required: " + "d" * 64
    notices = []
    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)
    monkeypatch.setattr(q, "require_lease", lambda _holder: None)
    monkeypatch.setattr(q, "inspect", lambda _n: {"headRefName": "sc/issue-42-x", "headRefOid": SHA})
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: "b" * 40)
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: None)
    monkeypatch.setattr(q, "visual_approval_notice", lambda *args: notices.append(args))
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("unexpected merge or publication"))
    monkeypatch.setattr(q, "git", lambda *args, **kwargs: pytest.fail("unexpected Git mutation"))

    def reject(*args):
        raise q.VisualApprovalRequired(reason)

    monkeypatch.setattr(q, "prepare", reject)
    with pytest.raises(q.VisualApprovalRequired, match="owner approval required"):
        q.integrate(42, apply, "holder")
    assert notices == ([(42, SHA, reason)] if apply else [])


@pytest.mark.parametrize("selected,changed,expected", [
    (["heavy", "guard-b", "own", "guard-a", "other"], ["own"],
     ["own", "guard-b", "guard-a", "heavy", "other"]),
    (["heavy", "guard-a", "guard-b"], ["guard-b"],
     ["guard-b", "guard-a", "heavy"]),
    (["other", "heavy"], ["unselected"], ["other", "heavy"]),
    ([], ["own"], []),
])
def test_ship_order_prioritises_author_and_ring1_without_changing_selection(selected, changed, expected):
    from collections import Counter
    original = selected.copy()
    result = fast_gate.ship_order(selected, changed, ("guard-a", "guard-b"))
    assert result == expected
    assert Counter(result) == Counter(original)
    assert selected == original
