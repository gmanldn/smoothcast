"""The coordinator waits for the room check as it does for the identity check (#3889)."""
from __future__ import annotations

from fnmatch import fnmatchcase
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import hold_ledger
import integration_queue as q

BASE, HEAD, MERGED, OLD = "a" * 40, "b" * 40, "c" * 40, "d" * 40
CREATED = "2027-01-02T12:00:00Z"
START = q.datetime(2027, 1, 2, 12, tzinfo=q.timezone.utc).timestamp()
ROOM_TEST = "tests/test_portal_uploads.py::test_a_guest_cannot_upload"


def run(workflow, conclusion="success", **change):
    return {"id": 1 if workflow == q.IDENTITY_WORKFLOW else 2, "path": workflow, "event": "pull_request",
            "head_sha": HEAD, "status": "completed" if conclusion else "in_progress", "conclusion": conclusion,
            "created_at": CREATED, "html_url": f"https://example.invalid/{workflow}", **change}


IDENTITY, ROOM = run(q.IDENTITY_WORKFLOW), run(q.ROOM_WORKFLOW)


def payload(*rows):
    return {"total_count": len(rows), "workflow_runs": list(rows)}


@pytest.mark.parametrize("rows, age, verdict", [
    ([IDENTITY, ROOM], 60, "pass"),
    ([IDENTITY, run(q.ROOM_WORKFLOW, None)], 60, "pending"),
    ([IDENTITY, run(q.ROOM_WORKFLOW, None, status="queued")], 9 * 3600, "pending"),  # a long runner queue
    ([run(q.IDENTITY_WORKFLOW, None), ROOM], 60, "pending"),
    ([IDENTITY, run(q.ROOM_WORKFLOW, "failure")], 60, "fail"),
    ([IDENTITY, run(q.ROOM_WORKFLOW, "cancelled")], 60, "fail"),
    ([run(q.IDENTITY_WORKFLOW, None), run(q.ROOM_WORKFLOW, "failure")], 60, "fail"),
    ([run(q.IDENTITY_WORKFLOW, "failure"), run(q.ROOM_WORKFLOW, None)], 60, "fail"),
    # A rerun counts, not the run before it.
    ([IDENTITY, run(q.ROOM_WORKFLOW, "failure"), run(q.ROOM_WORKFLOW, id=3)], 60, "pass"),
    # The source head is red by design until its PATCH is allocated: another head never counts.
    ([IDENTITY, run(q.ROOM_WORKFLOW, "failure", head_sha=OLD)], 60, "pending"),
    ([IDENTITY, run(q.ROOM_WORKFLOW, head_sha=OLD)], 60, "pending"),
    ([IDENTITY, run(q.ROOM_WORKFLOW, event="push")], 60, "pending"),
])
def test_both_checks_decide_on_the_exact_head(rows, age, verdict):
    assert q.hosted_run_state(payload(*rows), HEAD, START + age) == verdict


def test_a_room_check_that_never_starts_is_held_and_never_waited_on_for_ever():
    limit = q.ROOM_START_LIMIT
    assert q.hosted_run_state(payload(IDENTITY), HEAD, START + limit - 1) == "pending"
    assert q.hosted_run_state(payload(IDENTITY), HEAD, START + limit) == "fail"
    # A later rerun of the identity check does not start the clock again.
    later = run(q.IDENTITY_WORKFLOW, id=9, created_at="2027-01-02T12:09:59Z")
    assert q.hosted_run_state(payload(IDENTITY, later), HEAD, START + limit) == "fail"
    # Nothing is concluded from an answer that is incomplete or carries no time.
    assert q.hosted_run_state({"total_count": 2, "workflow_runs": [IDENTITY]}, HEAD, START + limit) == "pending"
    assert q.hosted_run_state(payload(run(q.IDENTITY_WORKFLOW, created_at=None)), HEAD, START + limit) == "pending"
    assert q.hosted_run_state(payload(), HEAD, START + limit) == "pending"
    assert q.hosted_run_state("junk", HEAD, START + limit) == "pending"


def test_an_allocated_head_always_starts_the_room_check():
    """Every allocation changes src/version.py, so no path filter may leave that file out."""
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load((ROOT / q.ROOM_WORKFLOW).read_text(encoding="utf-8"))
    pull = workflow.get("on", workflow.get(True))["pull_request"]
    assert set(pull) == {"branches", "paths-ignore"} and pull["branches"] == ["develop"]
    assert not any(fnmatchcase(q.VERSION_PATH, pattern) for pattern in pull["paths-ignore"])


def github(rows, *, log="", jobs=("failure",)):
    """The coordinator's own gh calls, answered from *rows*."""
    def call(*args):
        if args[1:3] == ("run", "view"):
            return log
        if args[-1].endswith("/jobs"):
            return json.dumps({"jobs": [{"id": 9, "name": "Auth, uploads and room control (headless)",
                                         "conclusion": conclusion} for conclusion in jobs]})
        return json.dumps(payload(*rows))
    return call


@pytest.fixture
def lane(monkeypatch, tmp_path):
    """One queued PR whose head is already allocated on the current develop."""
    calls = []
    monkeypatch.setattr(q, "_retained", {})
    monkeypatch.setattr(q, "_parked", {})
    monkeypatch.setattr(q, "_holds_path", lambda: tmp_path / hold_ledger.HOLDS_NAME)
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-7-x", "headRefOid": HEAD})
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: BASE)
    monkeypatch.setattr(q, "remote_base", lambda: BASE)
    monkeypatch.setattr(q, "prepare", lambda *args: HEAD)
    monkeypatch.setattr(q, "refresh", lambda: MERGED)
    monkeypatch.setattr(q, "exact_merge_readback", lambda *args: True)
    monkeypatch.setattr(q.review_handoff, "report", lambda *args: None)
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: None)
    monkeypatch.setattr(q.time, "time", lambda: START + 60)
    monkeypatch.setattr(q, "gh", lambda *args: calls.append(args))
    return calls


def test_a_green_identity_check_alone_no_longer_merges(monkeypatch, lane):
    monkeypatch.setattr(q, "run", github([IDENTITY, run(q.ROOM_WORKFLOW, None)]))
    assert q.integrate(7, True, "holder") is False
    assert lane == []
    monkeypatch.setattr(q, "run", github([IDENTITY, ROOM]))
    assert q.integrate(7, True, "holder") is True
    assert lane == [("pr", "merge", "7", "--merge", "--match-head-commit", HEAD)]


def test_a_red_room_check_holds_the_pr_names_the_tests_and_lifts_when_rerun_green(monkeypatch, lane):
    log = f"Auth\tstep\t2027-01-02T12:03:00.1Z FAILED {ROOM_TEST} - AssertionError\n" * 2
    monkeypatch.setattr(q, "run", github([IDENTITY, run(q.ROOM_WORKFLOW, "failure")], log=log))
    with pytest.raises(q.Refused, match="test_a_guest_cannot_upload"):
        q.integrate(7, True, "holder")
    with pytest.raises(q.Unchanged, match="backing off"):
        q.integrate(7, True, "holder")
    assert [call[:2] for call in lane] == [("pr", "comment")]  # told once, never merged
    assert "pytest -q tests/test_portal_uploads.py" in lane[0][-1]
    assert hold_ledger.load(q._holds_path())["7"]["hosted"]["tests"] == [ROOM_TEST]
    monkeypatch.setattr(q, "run", github([IDENTITY, run(q.ROOM_WORKFLOW, "failure"), run(q.ROOM_WORKFLOW, id=3)]))
    assert q.integrate(7, True, "holder") is True


def test_the_hold_says_when_the_room_check_did_not_start_or_was_cancelled(monkeypatch, lane):
    missing = hold_ledger.hosted_failure(github([IDENTITY]), "o/r", HEAD)
    assert "did not start" in missing["reason"] and missing["tests"] == []
    cancelled = hold_ledger.hosted_failure(
        github([IDENTITY, run(q.ROOM_WORKFLOW, "cancelled")], jobs=("cancelled",)), "o/r", HEAD)
    assert "gh run rerun 2 --failed" in cancelled["reason"]


def test_the_pending_head_goes_first_so_other_merges_do_not_restart_its_checks(monkeypatch, lane):
    aged = {"createdAt": "2026-12-14T00:00:00Z"}
    rows = [{"number": 3, "headRefOid": OLD, **aged}, {"number": 7, "headRefOid": HEAD, **aged},
            {"number": 5, "headRefOid": OLD, "labels": [{"name": "release-blocker"}]}]
    assert q.queue_order(rows) == [3, 5, 7]
    monkeypatch.setattr(q, "run", github([IDENTITY, run(q.ROOM_WORKFLOW, None)]))
    assert q.integrate(7, True, "holder") is False
    assert q.queue_order(rows) == [7, 3, 5]
    # Its author pushed: nothing is pending any more, so it waits its turn again.
    assert q.queue_order([rows[0], {**rows[1], "headRefOid": OLD}, rows[2]]) == [3, 5, 7]
    # Red: held, and the others go on.
    monkeypatch.setattr(q, "run", github([IDENTITY, run(q.ROOM_WORKFLOW, "failure")]))
    with pytest.raises(q.Refused):
        q.integrate(7, True, "holder")
    assert q.queue_order(rows) == [3, 5, 7]
