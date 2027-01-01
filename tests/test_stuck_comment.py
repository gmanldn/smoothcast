"""A stuck PR says on itself what it needs and from whom (#10763). Offline: GitHub is a fake."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts" / "ci")]

import integration_queue as q
import queue_explain
import stuck_comment

HEAD, PUSHED, DEV, NOW = "a" * 40, "b" * 40, "d" * 40, 1_000_000.0
AUTH, FRESH = sorted(queue_explain.AWAITING_ALLOCATION)
PRECHECK = "Reject unallocated ticket submissions before expensive checks"
BY_DESIGN = {AUTH: "failure", FRESH: "failure", "Debt ratchets": "success"}


class GitHub:
    """One open PR, its checks and its comments. Any call it does not know is a test failure."""

    def __init__(self, **row):
        made = datetime.fromtimestamp(NOW - 3 * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.row = {"number": 7, "title": "fix: a thing", "headRefOid": HEAD, "headRefName": "sc/issue-12-abc",
                    "createdAt": made, "isDraft": False, "isCrossRepository": False, "mergeable": "MERGEABLE",
                    "labels": [{"name": "ready"}], **row}
        self.checks, self.auth_step, self.subject = dict(BY_DESIGN), PRECHECK, "fix: a thing"
        self.comments, self.calls, self.broken = [], [], ()
        self.answers, self.pauses = [], []
        self.memo, self.records, self.logged = {}, {"conflicts": {}, "approvals": {}, "holds": {}}, []

    def __call__(self, *args):
        self.calls.append(args)
        text = " ".join(args)
        if any(word in text for word in self.broken):
            raise q.Refused("gh api failed (1)")
        if args[:2] == ("pr", "list"):
            if self.answers:
                self.row["mergeable"] = self.answers.pop(0)
            return json.dumps([self.row])
        if args == ("api", "user"):
            return '{"login": "owner"}'
        if args[:3] == ("api", "-X", "POST") and args[3].endswith("/issues/7/comments"):
            self.comments.append({"id": 900 + len(self.comments), "user": {"login": "owner"}, "body": args[5][5:]})
            return json.dumps(self.comments[-1])
        if args[:3] == ("api", "-X", "PATCH"):
            row = next(c for c in self.comments if args[3].endswith(f"/issues/comments/{c['id']}"))
            row["body"] = args[5][5:]
            return json.dumps(row)
        path = args[1]
        if "/check-runs" in path:
            return json.dumps({"check_runs": [
                {"id": n, "name": name, "conclusion": end, "status": "completed"}
                for n, (name, end) in enumerate(self.checks.items(), 1)]})
        if "/actions/jobs/" in path:
            return json.dumps({"steps": [{"name": "checkout", "conclusion": "success"},
                                         {"name": self.auth_step, "conclusion": "failure"}]})
        if "/commits/" in path:
            return json.dumps({"commit": {"message": self.subject}, "parents": [{"sha": DEV}]})
        if "/issues/7/comments" in path:
            return json.dumps(self.comments)
        raise AssertionError(args)

    def look(self, after=0.0, spent=lambda: False):
        stuck_comment.update(gh=self, repo="gmanldn/smoothcast", label="ready", **self.records, memo=self.memo,
                             save=lambda memo: json.dumps(memo), now=NOW + after, spent=spent, log=self.logged.append,
                             pause=self.pauses.append)
        return self.comments[-1]["body"] if self.comments else ""

    def writes(self):
        return [args[2] for args in self.calls if args[:2] == ("api", "-X")]


def test_an_unqueued_pr_says_it_must_be_queued():
    body = GitHub(labels=[]).look()
    assert "author or a reviewer:** queue it" in body and "`sc-integration-ready`" in body
    assert AUTH not in body and FRESH not in body


def test_a_draft_says_it_is_a_draft_and_names_no_check_that_is_red_by_design():
    body = GitHub(labels=[], isDraft=True).look()
    assert "still a draft" in body and AUTH not in body and FRESH not in body


@pytest.mark.parametrize("draft", [True, False])
def test_only_the_real_failing_check_is_named(draft):
    hub = GitHub(labels=[], isDraft=draft)
    hub.checks["Debt ratchets"] = "failure"
    body = hub.look()
    assert "author:** fix this and push: failing check Debt ratchets." in body
    assert AUTH not in body and FRESH not in body


def test_the_room_check_is_named_when_it_failed_after_the_patch_test():
    hub = GitHub(labels=[], isDraft=True)
    hub.auth_step = "Test loopback room authentication, revocation and uploads"
    body = hub.look()
    assert f"failing check {AUTH}." in body and FRESH not in body


def test_an_allocated_head_names_both_checks_once_it_is_queued():
    hub = GitHub()
    hub.subject = queue_explain.PATCH_SUBJECT
    assert f"failing check {AUTH}, {FRESH}." in hub.look()


@pytest.mark.parametrize("records, words", [
    ({"conflicts": {"7": {"head": HEAD}}}, ["author:** resolve the conflict", "agent.py recover 12"]),
    ({"approvals": {"7": {"head": HEAD}}}, ["owner:** approve", "approve_visual.py 7"]),
    ({"holds": {"7": {"head": HEAD, "reason": "visual", "approvals": ""}}}, ["owner:** approve"]),
    ({"holds": {"7": {"head": HEAD, "reason": "Debt ratchets failed: x"}}}, ["author:** fix", "Debt ratchets failed: x"]),
])
def test_the_coordinators_own_records_decide_first(records, words):
    hub = GitHub()
    hub.records.update(records)
    body = hub.look()
    assert all(word in body for word in words), body


def test_github_reports_the_conflict_of_a_pr_nobody_queued():
    assert "resolve the conflict" in GitHub(labels=[], mergeable="CONFLICTING").look()
    assert GitHub(mergeable="CONFLICTING").look() == ""  # expected noise once the coordinator has it


def test_a_conflict_github_is_still_working_out_changes_nothing():
    hub = GitHub(labels=[], mergeable="CONFLICTING")
    first = hub.look()
    for after, state in ((600, "UNKNOWN"), (1200, "CONFLICTING"), (1800, "UNKNOWN")):
        hub.row["mergeable"] = state
        assert hub.look(after) == first
    assert hub.writes() == ["POST"]
    assert GitHub(labels=[], mergeable="UNKNOWN").look() == ""


def test_unknown_is_asked_again_and_the_answer_is_used():
    hub = GitHub(labels=[])
    hub.answers = ["UNKNOWN", "UNKNOWN", "CONFLICTING"]
    assert "resolve the conflict" in hub.look()
    assert hub.pauses == [stuck_comment.ASK_AGAIN] * 2 and hub.logged == []


def test_a_pr_that_stays_unknown_is_said_and_asked_about_in_the_next_pass():
    hub = GitHub(labels=[], mergeable="UNKNOWN")
    assert hub.look() == "" and len(hub.pauses) == stuck_comment.ASKS - 1
    assert "asking again in the next pass" in hub.logged[0]
    hub.row["mergeable"] = "MERGEABLE"
    assert "queue it" in hub.look(60)


def test_asking_again_stops_when_the_time_is_over_and_never_waits_for_a_queued_pr():
    hub = GitHub(labels=[], mergeable="UNKNOWN")
    hub.look(spent=lambda: True)
    assert hub.pauses == []
    hub = GitHub(mergeable="UNKNOWN")
    hub.look()
    assert hub.pauses == []


def test_a_deleted_comment_is_written_again_once():
    hub = GitHub(labels=[])
    hub.look()
    hub.comments.clear()
    hub.row["isDraft"], hub.broken = True, ("PATCH",)
    assert hub.look(600) == ""
    hub.broken = ()
    assert "still a draft" in hub.look(1200) and len(hub.comments) == 1


def test_one_comment_is_edited_when_the_reason_changes_and_never_repeated():
    hub = GitHub(labels=[])
    first = hub.look()
    assert hub.look(600) == first and hub.look(7200) == first
    assert hub.writes() == ["POST"]
    hub.row.update(headRefOid=PUSHED)
    hub.checks["Debt ratchets"] = "failure"
    assert "Debt ratchets" in hub.look(7300)
    hub.checks["Debt ratchets"] = "success"
    hub.row["labels"] = [{"name": "ready"}]
    assert "Nothing is needed from anyone now" in hub.look(7400)
    assert len(hub.comments) == 1 and hub.writes() == ["POST", "PATCH", "PATCH"]


def test_a_lost_record_finds_the_comment_again_but_never_takes_another_persons():
    hub = GitHub(labels=[])
    hub.look()
    hub.memo.clear()
    hub.look(600)
    assert hub.writes() == ["POST"]
    other = GitHub(labels=[])
    other.comments = [{"id": 1, "user": {"login": "guest"}, "body": stuck_comment.MARKER + " quoted"}]
    other.look()
    assert other.comments[0]["body"].endswith("quoted") and len(other.comments) == 2


@pytest.mark.parametrize("row", [
    {"title": "[2.10, hold until 2.9.0 ships] feat: x"}, {"title": "[2.9 draft, hold for the owner's TV test] x"},
    {"isCrossRepository": True}, {"headRefName": "dependabot/pip/x"},
    {"createdAt": datetime.fromtimestamp(NOW - 600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}])
def test_held_foreign_and_young_prs_are_left_alone(row):
    hub = GitHub(labels=[], **row)
    assert hub.look() == "" and len(hub.calls) == 1


def test_a_title_that_only_mentions_hold_is_not_a_hold():
    assert GitHub(labels=[], title="fix: hold the TV bar steady").look()


def test_a_queued_pr_with_nothing_in_the_way_gets_no_comment():
    assert GitHub().look() == ""


@pytest.mark.parametrize("broken", ["POST", "/check-runs", "api user"])
def test_a_failed_read_or_write_is_logged_and_tried_again(broken):
    hub = GitHub(labels=[])
    hub.broken = (broken,)
    assert hub.look() == ""
    hub.broken = ()
    assert "queue it" in hub.look(600) and len(hub.comments) == 1


def test_a_quoted_reason_notifies_nobody():
    hub = GitHub()
    hub.records["holds"] = {"7": {"head": HEAD, "reason": "see @owner <!-- sc-claim"}}
    body = hub.look()
    assert "@owner" not in body and body.count("<!--") == 1


def test_no_pr_is_read_once_the_time_is_spent():
    hub = GitHub(labels=[])
    assert hub.look(spent=lambda: True) == "" and len(hub.calls) == 1
    assert "queue it" in hub.look(600)


@pytest.fixture
def coordinator(monkeypatch, tmp_path):
    monkeypatch.setattr(q, "_stuck_due", float("-inf"))
    monkeypatch.setattr(q, "_conflicts_path", lambda: tmp_path / q.CONFLICTS_NAME)
    monkeypatch.setattr(q, "lease_acquire", lambda _holder: True)
    monkeypatch.setattr(q.stuck_prs, "check", lambda **_kwargs: {"7:x:y": True})
    return tmp_path


def test_the_coordinator_writes_the_comment_within_its_own_time_limit(coordinator, monkeypatch):
    hub, limits = GitHub(labels=[{"name": "other"}]), []

    def run(program, *args):
        assert program == "gh"
        limits.append(q._advisory_deadline.get() - q.time.monotonic())
        return hub(*args)
    monkeypatch.setattr(q, "run", run)
    monkeypatch.setattr(q.time, "time", lambda: NOW)
    assert q.watch_stuck("holder") is True
    assert "queue it" in hub.comments[0]["body"]
    assert limits and max(limits) <= q.STUCK_COMMENT_BUDGET and q._advisory_deadline.get() is None
    assert json.loads((coordinator / "sc-integration-stuck-comments.json").read_text())["7"]["id"] == 900
    hub.calls.clear()
    monkeypatch.setattr(q, "_stuck_due", float("-inf"))
    assert q.watch_stuck("holder") is True  # the stored record is enough: one list, nothing else
    assert [args[:2] for args in hub.calls] == [("pr", "list")]


@pytest.mark.parametrize("error", [q.Refused("offline"), KeyError("number"), subprocess.TimeoutExpired("gh", 1)])
def test_no_comment_failure_reaches_the_merge_loop(coordinator, monkeypatch, capsys, error):
    def run(*_args):
        raise error
    monkeypatch.setattr(q, "run", run)
    assert q.watch_stuck("holder") is True
    assert q._advisory_deadline.get() is None and "stuck PR comments deferred" in capsys.readouterr().out
    assert (coordinator / "sc-integration-stuck.json").is_file()  # the older notice still worked


def test_a_broken_helper_cannot_stop_the_coordinator(coordinator, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "stuck_comment", None)  # importing it now raises ImportError
    assert q.watch_stuck("holder") is True
    assert "stuck PR comments deferred: ModuleNotFoundError" in capsys.readouterr().out
    assert "\nimport stuck_comment" not in Path(q.__file__).read_text(encoding="utf-8")


def test_the_coordinator_starts_the_way_its_service_starts_it():
    done = subprocess.run([sys.executable, "-B", "scripts/ci/integration_queue.py", "--help"], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert {"scripts/ci/stuck_comment.py", "scripts/queue_explain.py"} <= set(q.RUNTIME_HELPERS)
