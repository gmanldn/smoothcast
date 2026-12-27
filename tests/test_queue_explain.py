"""Whose turn a queued PR is, read from GitHub alone (#10012)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import queue_explain as e
import queue_health as q

NOW = datetime(2026, 12, 26, 23, 40, tzinfo=timezone.utc)
SRC, MERGE, PATCH, DEV, OLD = "a" * 40, "b" * 40, "c" * 40, "d" * 40, "0" * 40
GATES = sorted(e.AWAITING_ALLOCATION)


def stamp(mins: float) -> str:
    return (NOW - timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ")


def commit(subject, parents=(), mins=5.0):
    return {"commit": {"message": subject + "\n\nbody", "committer": {"date": stamp(mins)}},
            "parents": [{"sha": sha} for sha in parents]}


def run(name, conclusion="success", status="completed", ident=1, mins=5.0):
    return {"name": name, "conclusion": conclusion, "status": status, "id": ident, "started_at": stamp(mins)}


def paused(head=SRC):
    return {"body": f"Integration paused for source head `{head}`: visual acceptance oracle changed; "
                    "owner approval required: " + "9" * 64 + ".\n\nThe protected visual acceptance oracle..."}


def refused(head=SRC, why="Debt ratchets failed: tests/test_x.py::test_y"):
    return {"body": f"Integration cannot admit this PR at source head `{head}`: {why}.\n\nFailed run: ..."}


class Hub:
    """A recording fake of the four GitHub reads; every other path is a test failure."""

    def __init__(self, *, commits, comments=(), runs=(), pulls=()):
        self.commits, self.comments, self.runs, self.pulls = commits, list(comments), list(runs), list(pulls)
        self.calls: list[str] = []

    def __call__(self, path):
        self.calls.append(path)
        if "/check-runs" in path:
            return {"check_runs": self.runs}
        if "/commits/" in path:
            return self.commits[path.rsplit("/", 1)[1]]
        if "/comments" in path:
            return self.comments
        if "/pulls?state=open" in path:
            return self.pulls
        if "/pulls?state=closed" in path:
            return []
        if "/issues?labels=" in path:
            return [{"number": pull["number"], "created_at": pull["created_at"], "pull_request": {},
                     "labels": pull["labels"]} for pull in self.pulls]
        raise AssertionError(path)


ALLOCATED = {PATCH: commit(e.PATCH_SUBJECT, [MERGE]), MERGE: commit(e.MERGE_SUBJECTS[0], [DEV, SRC])}


def test_source_head_steps_back_over_the_coordinators_merge_and_patch():
    assert e.source_head(Hub(commits=ALLOCATED), PATCH)[:2] == (SRC, True)
    direct = {PATCH: commit(e.PATCH_SUBJECT, [SRC]), SRC: commit("fix: author work", [DEV])}
    assert e.source_head(Hub(commits=direct), PATCH)[:2] == (SRC, True)
    hub = Hub(commits={SRC: commit("fix: author work", [DEV])})
    assert e.source_head(hub, SRC)[:2] == (SRC, False) and len(hub.calls) == 1


def test_an_author_commit_that_borrows_the_patch_subject_on_a_merge_is_not_an_allocation():
    forged = {PATCH: commit(e.PATCH_SUBJECT, [SRC, DEV])}
    assert e.source_head(Hub(commits=forged), PATCH)[:2] == (PATCH, False)


def test_owner_approval_notice_for_this_source_survives_the_coordinators_reallocation():
    turn, text, _since = e.explain(Hub(commits=ALLOCATED, comments=[refused(OLD), paused()]), 7, PATCH)
    assert turn == e.OWNER and text.startswith("waiting on owner: visual acceptance oracle changed")


def test_a_push_clears_an_older_notice_and_the_checks_then_decide():
    hub = Hub(commits={SRC: commit("fix: pushed again", [DEV])}, comments=[paused(OLD)],
              runs=[run(GATES[0], "failure"), run(GATES[1], "failure", ident=2), run("Debt ratchets", ident=3)])
    assert e.explain(hub, 7, SRC)[:2] == (e.COORDINATOR, "queued; waiting for coordinator PATCH allocation")


def test_only_the_newest_coordinator_verdict_counts():
    hub = Hub(commits=ALLOCATED, comments=[refused(), {"body": "Adopted by agent-1"}, refused(OLD)],
              runs=[run("Debt ratchets")])
    assert e.explain(hub, 7, PATCH)[0] == e.COORDINATOR  # the stale refusal names another push


def test_refusal_and_conflict_notices_are_the_authors_turn():
    turn, text, _ = e.explain(Hub(commits=ALLOCATED, comments=[refused()]), 7, PATCH)
    assert (turn, text) == (e.AUTHOR, "waiting on author: Debt ratchets failed: tests/test_x.py::test_y")
    conflict = {"body": f"Integration conflict for PR #7 at head `{SRC[:12]}`: develop changed the same lines in"}
    assert e.explain(Hub(commits=ALLOCATED, comments=[conflict]), 7, PATCH)[0] == e.AUTHOR


@pytest.mark.parametrize("allocated, runs, turn, words", [
    (False, [run(GATES[0], "failure"), run("Debt ratchets", "failure", ident=2)], e.AUTHOR, "failing check Debt ratchets"),
    (True, [run(GATES[0], "failure"), run("Debt ratchets", ident=2)], e.AUTHOR, "failing check " + GATES[0]),
    (True, [run(GATES[0], None, "in_progress"), run("Debt ratchets", ident=2)], e.CI, "checks running"),
    (True, [run(GATES[0]), run("Debt ratchets", ident=2)], e.COORDINATOR, "checks green"),
    (True, [run(GATES[0], "cancelled"), run("Debt ratchets", ident=2)], e.COORDINATOR, "cancelled"),
    (True, [run(GATES[0], "failure", ident=1), run(GATES[0], ident=9)], e.COORDINATOR, "checks green"),
    (True, [], e.COORDINATOR, "no checks reported"),
    (False, [], e.COORDINATOR, "PATCH allocation"),
])
def test_checks_decide_whose_turn_it_is(allocated, runs, turn, words):
    got = e.checks({"check_runs": runs}, allocated)
    assert got[0] == turn and words in got[1], got


def test_an_unreadable_github_answer_explains_nothing_and_never_raises():
    def broken(_path):
        raise OSError("gh failed")
    assert e.explain(broken, 7, SRC) is None
    assert e.explain(lambda _path: "not json", 7, SRC) is not None  # degrades to the checks verdict


def pull(number, head, mins):
    return {"number": number, "created_at": stamp(mins), "draft": False, "auto_merge": None,
            "labels": [{"name": q.LABEL}], "base": {"ref": "develop", "sha": DEV},
            "head": {"ref": f"sc/issue-{number}-x", "sha": head, "repo": {"full_name": "gmanldn/smoothcast"}}}


def test_report_names_who_must_act_and_does_not_cry_stall_over_held_prs(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "_memo_path", lambda: tmp_path / "none.json")
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)
    hub = Hub(commits=ALLOCATED, comments=[paused()], pulls=[pull(7, PATCH, 1400)])
    out = q.report(hub, NOW, explain=True)
    assert "  needs the owner: #7" in out
    assert not any(line.startswith("WARNING") for line in out), out
    assert any(line.startswith("  #7 " + PATCH[:12] + " 1400 min: waiting on owner:") for line in out), out


def test_stall_is_judged_by_how_long_the_current_head_stood_still_not_by_pr_age(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "_memo_path", lambda: tmp_path / "none.json")
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)
    fresh = Hub(commits={SRC: commit("fix: just pushed", [DEV], mins=600)}, pulls=[pull(7, SRC, 1400)],
                runs=[run(GATES[0], "failure", mins=3)])
    out = q.report(fresh, NOW, explain=True)
    assert not any(line.startswith("WARNING") for line in out), out
    assert any("PATCH allocation (this head for 3 min)" in line and "ESCALATE" not in line for line in out), out
    idle = Hub(commits={SRC: commit("fix: pushed an hour ago", [DEV], mins=60)}, pulls=[pull(7, SRC, 1400)],
               runs=[run(GATES[0], "failure", mins=58)])
    warned = [line for line in q.report(idle, NOW, explain=True) if line.startswith("WARNING")]
    assert warned == ["WARNING: #7 had nothing in the way for 58 min; the coordinator may be stalled "
                      "(CPU load or crashed)"]


def test_fleet_and_board_report_spends_no_extra_reads_unless_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "_memo_path", lambda: tmp_path / "none.json")
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)
    hub = Hub(commits=ALLOCATED, comments=[paused()], pulls=[pull(7, PATCH, 1400)])
    out = q.report(hub, NOW)
    assert len(hub.calls) == 3 and any(q.UNEXPLAINED in line for line in out)
    assert any(line.startswith("WARNING") for line in out)  # the cheap report is unchanged


def test_read_budget_bounds_a_long_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "_memo_path", lambda: tmp_path / "none.json")
    monkeypatch.setattr(q, "coordinator_reason", lambda: None)
    monkeypatch.setattr(e.Explainer, "LIMIT", 2)
    hub = Hub(commits={SRC: commit("fix: work", [DEV])}, pulls=[pull(n, SRC, 20) for n in (1, 2, 3, 4, 5)])
    out = q.report(hub, NOW, explain=True)
    assert "  3 more queued PRs were not explained (read budget)" in out
    assert sum(q.UNEXPLAINED in line for line in out if line.startswith("  #")) == 3
