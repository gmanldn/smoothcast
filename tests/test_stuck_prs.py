"""#8746: stuck PRs are announced once, long conflicts are released, approvals stay the owner's.

Offline: gh and the notifier are stubbed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS / "ci")]

import approve_visual
import stuck_prs

HEAD = "a" * 40
NOW = 100_000.0


def check(age=3 * 3600, conflicts=None, approvals=None, seen=None, labels=({"name": "ready"},),
          holds=None):
    calls, told = [], []
    created = datetime.fromtimestamp(NOW - age, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def gh(*args):
        calls.append(args)
        return json.dumps([{"number": 7, "headRefOid": HEAD, "createdAt": created,
                            "headRefName": "sc/issue-12-abc", "labels": list(labels)}]) if args[:2] == ("pr", "list") else ""

    kept = stuck_prs.check(gh=gh, repo="o/r", label="ready", conflicts=conflicts or {},
                           approvals=approvals or {}, seen=seen or {}, now=NOW, holds=holds,
                           tell=lambda *a: told.append(a), log=lambda *a: None)
    return kept, calls, told


def test_stuck_pr_is_announced_once_per_head_and_reason():
    assert not check(age=600)[2]
    kept, _calls, told = check()
    assert len(told) == 1
    assert not check(seen=kept)[2]


def test_a_held_pr_is_announced_with_the_reason_it_is_held():
    told = check(holds={"7": {"head": HEAD, "reason": "Debt ratchets failed: x"}})[2]
    assert told[0][1] == "held: Debt ratchets failed: x"


def test_unlabelled_pr_is_flagged_too():
    _kept, calls, told = check(labels=())
    assert "never merge by itself" in told[0][1] and len(calls) == 1


def test_only_a_long_conflict_is_closed_and_the_branch_is_kept():
    young = {"7": {"head": HEAD, "since": NOW - 60}}
    assert not [c for c in check(conflicts=young)[1] if c[:2] == ("pr", "close")]
    calls = check(conflicts={"7": {"head": HEAD, "since": NOW - 3 * 3600}})[1]
    closed = next(c for c in calls if c[:2] == ("pr", "close"))
    assert "--delete-branch" not in closed
    assert any(c[:3] == ("issue", "comment", "12") for c in calls)


def test_visual_approval_waits_for_the_owner():
    _kept, calls, told = check(approvals={"7": {"head": HEAD}})
    assert len(calls) == 1 and "approve_visual.py 7" in told[0][1]


def test_approval_adds_a_digest_without_dropping_others(monkeypatch, capsys):
    text = '[Service]\nEnvironment="SC_VISUAL_APPROVAL_DIGESTS=old"\n'
    once = approve_visual.with_digest(text, "new")
    assert 'DIGESTS=old new"' in once and approve_visual.with_digest(once, "new") == once
    assert approve_visual.with_digest("", "new").startswith("[Service]\n")
    monkeypatch.setenv("CLAUDECODE", "1")
    assert approve_visual.main(["7"]) == 2


def test_a_thirty_minute_author_hold_is_handed_back_on_its_ticket_once_per_head():
    """#10026: the PR stays open and queued; the ticket learns any agent may adopt it."""
    held = {"7": {"head": HEAD, "reason": "Debt ratchets failed: x", "since": NOW - 35 * 60}}
    kept, calls, told = check(age=40 * 60, holds=held)  # a young PR: the hold's clock decides (#10154)
    assert not told  # the two-hour desktop "stuck" notice is not brought forward
    posted = [c for c in calls if c[:3] == ("issue", "comment", "12")]
    assert len(posted) == 1 and not [c for c in calls if c[:2] == ("pr", "close")]
    body = posted[0][-1]
    assert "PR #7" in body and "held for 35 min" in body and HEAD in body and "Debt ratchets failed: x" in body
    assert "agent.py adopt 12 --why" in body
    assert not [c for c in check(age=40 * 60, holds=held, seen=kept)[1] if c[0] == "issue"]  # once per head
    assert check(age=40 * 60, holds=held, seen=kept)[0] == kept  # a young PR keeps its memo


def test_a_two_hour_author_hold_is_handed_back_on_its_ticket_once_per_head():
    """#10026: an old hold on an old PR is still handed back, once, with the PR left open."""
    held = {"7": {"head": HEAD, "reason": "Debt ratchets failed: x", "since": NOW - 3 * 3600}}
    kept, calls, _told = check(holds=held)
    posted = [c for c in calls if c[:3] == ("issue", "comment", "12")]
    assert len(posted) == 1 and not [c for c in calls if c[:2] == ("pr", "close")]
    body = posted[0][-1]
    assert "PR #7" in body and "held for 180 min" in body and HEAD in body and "Debt ratchets failed: x" in body
    assert "agent.py adopt 12 --why" in body
    assert not [c for c in check(holds=held, seen=kept)[1] if c[0] == "issue"]  # once per head


def test_young_owner_and_superseded_holds_are_not_handed_back():
    young = {"7": {"head": HEAD, "reason": "r", "since": NOW - stuck_prs.HAND_BACK_AFTER + 1}}
    owner = {"7": {"head": HEAD, "reason": "visual", "since": NOW - 9 * 3600, "approvals": ""}}
    pushed = {"7": {"head": "b" * 40, "reason": "r", "since": NOW - 9 * 3600}}
    undated = {"7": {"head": HEAD, "reason": "r", "since": True}}
    for holds in (young, owner, pushed, undated, None):
        assert not [c for c in check(holds=holds)[1] if c[0] == "issue"], holds
    notice = {"7": {"head": HEAD}}  # the approval notice wins over a stale ledger line
    old = {"7": {"head": HEAD, "reason": "r", "since": NOW - 9 * 3600}}
    assert not [c for c in check(holds=old, approvals=notice)[1] if c[0] == "issue"]
