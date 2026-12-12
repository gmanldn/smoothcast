"""#3417: narrowing a claim and ship-time checks never re-check stale predicted scope.

A fake GitHub comment ledger drives the real cmd_claim / conflicts path (no network).
Each relief case has a fail-closed twin for a genuine overlap.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent
import agent_leases

NOW = datetime(2026, 12, 4, 7, 0, tzinfo=timezone.utc)
ME, OTHER, RIVAL = "agent-me", "agent-other", "agent-rival"
MINE, THEIRS = 3417, 3394
LEASED = "src/portal_page_js.py"  # predicted for MINE, held by THEIRS' ship lease


class Hub:
    """In-memory issue comment ledger standing in for the GitHub API."""

    def __init__(self):
        self.comments: list[dict] = []
        self.next_id = 100

    def add(self, issue, who, files, *, phase, ttl, minutes_ago=1.0):
        at = NOW - timedelta(minutes=minutes_ago)
        self.next_id += 1
        self.comments.append({"id": self.next_id, "issue": issue,
                              "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "body": "Claim\n" + agent.claim_marker(who, files, ttl, at.timestamp(),
                                                                     phase=phase)})

    def post(self, number, body):
        self.next_id += 1
        self.comments.append({"id": self.next_id, "issue": number,
                              "created_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "body": body})
        return self.next_id

    def gh(self, *args):
        if args[:2] == ("-X", "DELETE"):
            cid = int(args[2].rsplit("/", 1)[-1])
            self.comments = [c for c in self.comments if c["id"] != cid]
        return {}

    def posted(self):
        return [c for c in self.comments if c["id"] > 200]


@pytest.fixture
def hub(monkeypatch):
    h = Hub()
    h.next_id = 100
    monkeypatch.setenv("SC_LOCAL_LEASES", "0")
    monkeypatch.setattr(agent, "agent_id", lambda: ME)
    monkeypatch.setattr(agent, "utcnow", lambda: NOW)
    monkeypatch.setattr(agent, "gh", h.gh)
    monkeypatch.setattr(agent, "issue_comments", lambda n, *a, **k: [c for c in h.comments if c["issue"] == n])
    monkeypatch.setattr(agent, "recent_comments", lambda *a, **k: list(h.comments))
    monkeypatch.setattr(agent, "load_issue", lambda n: {"state": "open", "labels": [],
                                                        "body": f"error: overlaps {LEASED}"})

    def post(number, body):
        h.next_id = max(h.next_id, 200)
        return h.post(number, body)

    monkeypatch.setattr(agent, "post_claim", post)
    return h


def live_scope(h, issue=MINE, who=ME):
    rows = [c for c in agent.active_claims(agent.parse_events(h.comments), NOW)
            if c["issue"] == issue and c["agent"] == who]
    return sorted(rows[-1]["files"]) if rows else None


def held_work_task(h, files, minutes_ago=1.0):
    h.add(MINE, ME, files, phase="work", ttl=15, minutes_ago=minutes_ago)
    h.add(THEIRS, OTHER, [LEASED], phase="ship", ttl=8)
    return {"issue": MINE, "files": sorted(files), "lease_phase": "work", "lease_ttl": 15}


def run_scope(monkeypatch, task, files, dirty=""):
    persisted = []
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *args, **kw: dirty if args[-1] == "HEAD" else "")
    monkeypatch.setattr(agent, "persist_private_task", lambda t: persisted.append(t) or True)
    code = agent.cmd_scope(agent.build_parser().parse_args(["scope", "--files", files]))
    return code, persisted


# ---- 1. agent.py scope --files <subset> --------------------------------------------------

def test_narrowing_drops_a_predicted_file_held_by_another_ship_lease(monkeypatch, hub):
    task = held_work_task(hub, ["scripts/agent.py", LEASED])
    code, persisted = run_scope(monkeypatch, task, "scripts/agent.py")
    assert code == 0
    assert task["files"] == ["scripts/agent.py"] and persisted
    assert live_scope(hub) == ["scripts/agent.py"]


def test_narrowing_keeps_test_and_doc_paths_in_the_lease(monkeypatch, hub, capsys):
    requested = ["scripts/agent.py", "scripts/agent_leases.py",
                 "tests/test_agent_leases.py", "docs/COORDINATION.md"]
    task = held_work_task(hub, [*requested, LEASED])
    code, _ = run_scope(monkeypatch, task,
                        "scripts/agent.py,scripts/agent_leases.py,tests/test_agent_leases.py,docs/COORDINATION.md")
    assert code == 0
    assert task["files"] == sorted(requested)
    assert live_scope(hub) == sorted(requested)
    assert "scope narrowed:" in capsys.readouterr().out


def test_narrowing_may_keep_a_file_that_a_later_ship_lease_overlaps(monkeypatch, hub):
    task = held_work_task(hub, ["scripts/agent.py", LEASED])
    assert run_scope(monkeypatch, task, LEASED)[0] == 0
    assert live_scope(hub) == [LEASED]


def test_narrowing_still_refuses_files_outside_the_lease(monkeypatch, hub):
    task = held_work_task(hub, ["scripts/agent.py", LEASED])
    assert run_scope(monkeypatch, task, "scripts/agent.py,src/other.py")[0] == 2
    assert run_scope(monkeypatch, task, "tests/test_agent_leases.py")[0] == 2  # not in this claim
    assert task["files"] == ["scripts/agent.py", LEASED] and not hub.posted()


def test_narrowing_still_refuses_a_same_ticket_rival(monkeypatch, hub):
    task = held_work_task(hub, ["scripts/agent.py", LEASED], minutes_ago=2)
    hub.add(MINE, RIVAL, ["scripts/agent.py"], phase="work", ttl=15, minutes_ago=1)
    assert run_scope(monkeypatch, task, "scripts/agent.py")[0] == 3
    assert task["files"] == ["scripts/agent.py", LEASED] and not hub.posted()


def test_lapsed_claim_gets_full_arbitration_when_narrowing(monkeypatch, hub):
    task = held_work_task(hub, ["scripts/agent.py", LEASED], minutes_ago=30)  # own claim expired
    assert run_scope(monkeypatch, task, LEASED)[0] == 3
    assert task["files"] == ["scripts/agent.py", LEASED]


# ---- 2. ship checks the real diff, not the predicted scope -----------------------------

def test_ship_renewal_near_expiry_uses_real_diff_not_predicted_scope(hub):
    task = held_work_task(hub, ["scripts/agent.py", LEASED], minutes_ago=12)  # renewal due
    assert agent.ensure_live_task_claim(task, {"scripts/agent.py", "tests/test_agent_leases.py"})
    assert live_scope(hub) == ["scripts/agent.py", "tests/test_agent_leases.py"]


def test_ship_refuses_when_the_real_diff_touches_the_leased_file(hub, capsys):
    task = held_work_task(hub, ["scripts/agent.py", LEASED], minutes_ago=12)
    assert not agent.ensure_live_task_claim(task, {"scripts/agent.py", LEASED})
    assert "another agent now owns this scope" in capsys.readouterr().out


@pytest.mark.parametrize(("diff", "expected"), [
    (set(), []),
    ({"tests/test_agent_leases.py"}, ["tests/test_agent_leases.py"]),
])
def test_ship_reclaim_uses_the_actual_test_file_diff(hub, diff, expected):
    task = held_work_task(hub, [LEASED], minutes_ago=30)  # expired: reclaim from the diff
    assert agent.ensure_live_task_claim(task, diff)
    assert live_scope(hub) == expected


def test_pending_pr_resume_hands_off_current_receipts_without_scope_recheck(monkeypatch, hub, capsys):
    """#3910: a current pending PR is handed to the coordinator, never resumed or re-merged in place.

    The #3417 real-diff guard now lives on the ship path (branch_diff /
    ensure_live_task_claim, covered above); resume only reconciles an already
    integrated receipt and otherwise preserves it for explicit handoff.
    """
    task = held_work_task(hub, ["scripts/agent.py", LEASED], minutes_ago=12)
    hub_gh = hub.gh
    monkeypatch.setattr(agent, "gh", lambda *a: {"state": "open"} if a[0].endswith(f"/issues/{MINE}") else hub_gh(*a))
    monkeypatch.setattr(agent, "git", lambda *args, **kw: "scripts/agent.py\n" if "diff" in args else "")
    assert agent.branch_diff() == {"scripts/agent.py"}
    monkeypatch.setattr(agent, "pending_pr_freshness", lambda t: "current")
    monkeypatch.setattr(agent, "recover_pending_pr", lambda t: pytest.fail("legacy reallocation"))
    assert agent.resume_pending_shipment(task) == 7
    out = capsys.readouterr().out
    assert "explicit coordinator handoff required (#3910)" in out
    # Never re-validates the stale predicted scope on the resume path.
    assert "owns this scope" not in out


def test_ship_scope_expansion_claims_the_diff_not_stale_predicted_paths(monkeypatch, hub, tmp_path):
    task = held_work_task(hub, ["scripts/agent.py", LEASED])
    monkeypatch.setattr(agent, "git", lambda *a, **k: str(tmp_path))
    assert agent.ensure_task_scope(task, ["scripts/agent.py", "scripts/agent_leases.py", "tests/t.py"])
    expected = ["scripts/agent.py", "scripts/agent_leases.py", "tests/t.py"]
    assert task["files"] == expected
    assert live_scope(hub) == expected


def test_ship_scope_expansion_still_refuses_a_leased_diff_file(monkeypatch, hub, tmp_path):
    task = held_work_task(hub, ["scripts/agent.py"])
    monkeypatch.setattr(agent, "git", lambda *a, **k: str(tmp_path))
    hub.add(THEIRS, OTHER, ["scripts/agent_leases.py"], phase="ship", ttl=8)
    assert not agent.ensure_task_scope(task, ["scripts/agent.py", "scripts/agent_leases.py"])
    assert task["files"] == ["scripts/agent.py"]


# ---- local host lease is not leaked by a refused claim -----------------------------------

def test_refused_claim_releases_its_local_host_lease(monkeypatch, hub, tmp_path):
    table = agent_leases.LocalLeaseTable(tmp_path)
    monkeypatch.setattr(agent, "_local_lease_table", lambda: table)
    hub.add(THEIRS, OTHER, [LEASED], phase="ship", ttl=8)
    code = agent.cmd_claim(argparse.Namespace(number=MINE, files=LEASED, ttl=None, phase="exclusive"))
    assert code == 3
    assert table.holder(MINE) is None  # a retry by a fresh identity is not self-blocked


def test_failed_claim_keeps_a_host_lease_it_already_held(monkeypatch, hub, tmp_path):
    table = agent_leases.LocalLeaseTable(tmp_path)
    table.acquire(MINE, ME, 15)
    monkeypatch.setattr(agent, "_local_lease_table", lambda: table)
    hub.add(THEIRS, OTHER, [LEASED], phase="ship", ttl=8)
    assert agent.cmd_claim(argparse.Namespace(number=MINE, files=LEASED, ttl=None, phase="exclusive")) == 3
    assert table.holder(MINE) == ME  # only what this call created is rolled back


def test_successful_claim_keeps_its_host_lease(monkeypatch, hub, tmp_path):
    table = agent_leases.LocalLeaseTable(tmp_path)
    monkeypatch.setattr(agent, "_local_lease_table", lambda: table)
    assert agent.cmd_claim(argparse.Namespace(number=MINE, files="scripts/agent.py", ttl=None, phase="work")) == 0
    assert table.holder(MINE) == ME


def test_prune_reaps_only_unrecorded_host_leases_of_dead_creators(tmp_path):
    table = agent_leases.LocalLeaseTable(tmp_path)
    for issue, who in ((1, "orphan"), (2, "recorded"), (3, "starting"), (4, "legacy")):
        table.acquire(issue, who, 15, now=1000)
    rec = tmp_path / "issue-3.json"
    rec.write_text(rec.read_text().replace(f'"pid": {__import__("os").getpid()}', '"pid": 424242'))
    (tmp_path / "issue-4.json").write_text('{"agent": "legacy", "expires": 99999999999}')
    def alive(pid, started=None):
        return pid == 424242  # issue 3's creator is still running
    assert table.orphans({"recorded"}, alive=alive, now=1001) == [(1, "orphan")]
    assert table.orphans({"recorded"}, alive=alive, now=1000 + 16 * 60) == []  # expired: nothing to reap



# ---- #3438: start treats ship leases on predicted paths as advisory; finish checks the diff ----

def start_claim(**extra):
    return agent.cmd_claim(argparse.Namespace(number=MINE, files="", ttl=None, phase="work",
                                              advisory_ship_leases=True, **extra))


def test_start_work_claim_warns_on_ship_lease_over_predicted_file(hub, capsys):
    hub.add(THEIRS, OTHER, [LEASED], phase="ship", ttl=8)
    assert start_claim() == 0  # LEASED is only predicted from the issue body
    out = capsys.readouterr().out
    assert "advisory" in out and LEASED in out
    assert live_scope(hub) == [LEASED]


def test_start_work_claim_still_refuses_same_ticket_rival_and_exclusive_lock(hub):
    hub.add(THEIRS, OTHER, [LEASED], phase="exclusive", ttl=60)  # legacy/manual lock
    assert start_claim() == 3
    hub.comments.clear()
    hub.add(MINE, RIVAL, [], phase="work", ttl=15)
    assert start_claim() == 3


def test_non_start_claims_keep_ship_leases_exclusive(hub):
    hub.add(THEIRS, OTHER, [LEASED], phase="ship", ttl=8)
    assert agent.cmd_claim(argparse.Namespace(number=MINE, files=LEASED, ttl=None, phase="work")) == 3


@pytest.mark.parametrize("diff,code", [("scripts/agent.py\n", None), (f"{LEASED}\n", 3)])
def test_finish_checks_the_real_diff_not_predicted_scope(monkeypatch, hub, capsys, diff, code):
    task = held_work_task(hub, ["scripts/agent.py", LEASED], minutes_ago=12)
    task["branch"] = "sc/issue-3417-x"

    def git(*args, **kw):
        if args[0] == "branch":
            return task["branch"]
        return diff if "diff" in args else ""

    monkeypatch.setattr(agent, "git", git)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "recover_pending_handover", lambda t: True)
    monkeypatch.setattr(agent, "at_released_head", lambda *a: False)

    class Past(Exception):
        pass

    def integrated_head(*a):
        raise Past  # the claim check passed; stop before handover I/O

    monkeypatch.setattr(agent.finish_resolve, "integrated_head", integrated_head)
    args = agent.build_parser().parse_args(["finish", "--done", "d", "--next", "n"])
    if code is None:  # predicted LEASED is held by a ship lease, but the diff never touches it
        with pytest.raises(Past):
            agent.cmd_finish(args)
        assert "owns this scope" not in capsys.readouterr().out
    else:  # fail-closed twin: the real diff touches the leased file
        assert agent.cmd_finish(args) == 3
