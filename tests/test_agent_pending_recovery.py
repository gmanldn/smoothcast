"""Recovery-only pickup never creates replacement work or skips a live lease."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def test_only_unique_original_pool_worktree_and_oldest_pr_first(monkeypatch, tmp_path):
    pool = tmp_path / "pool"
    pool.mkdir()
    blocks = []
    for n, suffix, parent in [(20, "a", pool), (10, "b", pool), (30, "c", tmp_path),
                               (40, "d", pool), (50, "e", pool)]:
        path = parent / f"smoothcast-issue-{n}-abc"
        path.mkdir()
        (path / ".git").touch()
        blocks.append(f"worktree {path}\nHEAD {'a' * 40}\nbranch refs/heads/sc/issue-{n}-{suffix}")
    monkeypatch.setattr(agent, "worktree_pool", lambda: pool)
    monkeypatch.setattr(agent, "git", lambda *a, **k: "\n\n".join(blocks))
    pending = {20: [(100, "sc/issue-20-a")], 10: [(200, "sc/issue-10-b")],
               30: [(90, "sc/issue-30-c")], 40: [(110, "sc/issue-40-other")],
               50: [(80, "sc/issue-50-e"), (81, "sc/issue-50-f")]}
    assert agent.pending_recovery_candidates(pending) == [
        (20, (100, "sc/issue-20-a")), (10, (200, "sc/issue-10-b"))]


def test_recovery_dispatch_retries_only_definite_contention(monkeypatch):
    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {})
    candidates = [(1, (100, "sc/issue-1-a")), (2, (101, "sc/issue-2-b")),
                  (3, (102, "sc/issue-3-c"))]
    monkeypatch.setattr(agent, "pending_recovery_candidates", lambda _: candidates)
    monkeypatch.setattr(agent, "ranked_candidates", lambda _: pytest.fail("new coding ranked"))
    calls = []

    def start(args, number):
        calls.append((number, args.number, args.recovery_expected))
        args.retry_selection = number == 1
        return 3 if number < 3 else 0

    monkeypatch.setattr(agent, "_start_ticket", start)
    args = agent.build_parser().parse_args(["start", "--recover-pending"])
    assert agent.cmd_start(args) == 3
    assert calls == [(1, 1, candidates[0][1]), (2, 2, candidates[1][1])]


def test_no_candidates_never_enters_new_dispatch(monkeypatch):
    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {})
    monkeypatch.setattr(agent, "pending_recovery_candidates", lambda _: [])
    monkeypatch.setattr(agent, "_start_ticket", lambda *a: pytest.fail("claimed"))
    monkeypatch.setattr(agent, "ranked_candidates", lambda *a: pytest.fail("new coding ranked"))
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "--recover-pending"])) == 3


@pytest.mark.parametrize("flags", [["1"], ["--fresh"], ["--new", "replacement"],
                                   ["--files", "src/a.py"], ["--lane", "mesh"]])
def test_recovery_mode_rejects_incompatible_selection(monkeypatch, flags):
    monkeypatch.setattr(agent, "git", lambda *a, **k: pytest.fail("called git"))
    with pytest.raises(SystemExit):
        agent.cmd_start(agent.build_parser().parse_args(["start", "--recover-pending", *flags]))


@pytest.mark.parametrize("pending,resume", [
    ([], None),
    ([], (Path("/original"), "sc/issue-1-a")),
    ([(101, "sc/issue-1-b")], (Path("/original"), "sc/issue-1-a")),
    ([(100, "sc/issue-1-a")], None),
    ([(100, "sc/issue-1-a"), (101, "sc/issue-1-b")], (Path("/original"), "sc/issue-1-a")),
])
def test_recovery_rechecks_under_claim_and_never_creates_worktree(monkeypatch, pending, resume):
    monkeypatch.setattr(agent, "load_issue", lambda _: {"state": "open", "body": "", "title": "test"})
    monkeypatch.setattr(agent, "related_work", lambda *a: [])
    monkeypatch.setattr(agent, "git", lambda *a, **k: "a" * 40)
    events = []
    monkeypatch.setattr(agent, "cmd_claim", lambda _: events.append("claim") or 0)
    monkeypatch.setattr(agent, "resumable_worktree",
                        lambda *a, **k: events.append("resume") or resume)
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: events.append("live") or {1: pending})
    monkeypatch.setattr(agent, "release", lambda *a: events.append("release"))
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: pytest.fail("created or mutated worktree"))
    args = agent.build_parser().parse_args(["start", "--recover-pending"])
    args.number = 1
    args.recovery_expected = (100, "sc/issue-1-a")
    assert agent._start_ticket(args, 1) == 3
    assert events == ["claim", "resume", "live", "release"]


def test_ordinary_start_prefers_coordinator_conflict_over_new_work(monkeypatch):
    request = agent.agent_repair.Request(100, "a" * 40, ("src/a.py",))
    expected = (100, "sc/issue-42-repair")
    monkeypatch.setattr(agent, "git", lambda *a, **k: "")
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "live_claims_for_cap", lambda: [])
    monkeypatch.setattr(agent, "cap_refusal", lambda *a, **k: "")
    monkeypatch.setattr(agent, "conflict_requests", lambda: {100: request})
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {42: [expected]})
    monkeypatch.setattr(agent, "pending_recovery_candidates",
                        lambda pending, *, repairs: [(42, expected)])
    monkeypatch.setattr(agent, "ranked_candidates", lambda _: pytest.fail("new work ranked first"))

    def start(args, number):
        assert number == 42 and args.recovery_expected == expected
        assert args.conflict_repair == request and args.files == "src/a.py"
        return 0

    monkeypatch.setattr(agent, "_start_ticket", start)
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "--worker-slot", "1"])) == 0


def test_conflict_dispatch_only_falls_back_after_definite_contention(monkeypatch):
    request = agent.agent_repair.Request(100, "a" * 40, ("src/a.py",))
    expected = (100, "sc/issue-42-repair")
    monkeypatch.setattr(agent, "conflict_requests", lambda: {100: request})
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {42: [expected]})
    monkeypatch.setattr(agent, "pending_recovery_candidates",
                        lambda pending, *, repairs: [(42, expected)])

    def refused(args, number):
        args.retry_selection = True
        return 3

    monkeypatch.setattr(agent, "_start_ticket", refused)
    assert agent.start_conflict_repair(agent.build_parser().parse_args(["start"])) is None

    def uncertain(args, number):
        args.retry_selection = False
        return 3

    monkeypatch.setattr(agent, "_start_ticket", uncertain)
    assert agent.start_conflict_repair(agent.build_parser().parse_args(["start"])) == 3
