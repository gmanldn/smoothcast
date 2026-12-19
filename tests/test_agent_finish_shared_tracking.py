"""#3519: finish's "issue advanced" guard on shared tracking issues (the #3492 shape).

Sweep PRs from other tickets say "Refs #3493 #3492". Once one merges after this
worktree's shipment, finish on #3492 must not read it as #3492 advancing: those
commits belong to #3493's lane. A successor's shipment on #3492 itself, or any
commit that Closes/Fixes #3492, still blocks finish until reviewed.
Offline: temporary repos, GitHub stubbed.
"""
from __future__ import annotations

import subprocess

import pytest

from test_agent_lifecycle import agent

N = 3492
BRANCH = f"sc/issue-{N}-abc123"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def ship_lane(repo, lane: int, subject: str, filename: str, *, closes: str = "") -> str:
    """Model one ticket shipment: a side commit merged into develop by the coordinator."""
    back = git(repo, "branch", "--show-current")
    git(repo, "checkout", "-q", "-B", f"lane-{filename}", "develop")
    (repo / filename).write_text(filename, encoding="utf-8")
    git(repo, "add", filename)
    git(repo, "commit", "-qm", subject + (f"\n\n{closes}" if closes else ""))
    side = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "develop")
    git(repo, "merge", "-q", "--no-ff", "-m",
        f"{subject} (#99)\n\nRefs #{lane}\n\nQueued source SHA: {side}\n", side)
    git(repo, "push", "-q", "origin", "develop")
    git(repo, "checkout", "-q", back)
    return side


class PastGuard(Exception):
    pass


@pytest.fixture
def worker(tmp_path, monkeypatch):
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", "-b", "develop", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "checkout", "-q", "-b", "develop")
    (repo / "base.txt").write_text("base", encoding="utf-8")
    git(repo, "add", "base.txt")
    git(repo, "commit", "-qm", "base")
    git(repo, "push", "-q", "origin", "develop")
    head = ship_lane(repo, N, f"test: own sweep fix (Refs #{N})", "own.txt")
    git(repo, "checkout", "-q", "-B", BRANCH, head)
    monkeypatch.setattr(agent, "ROOT", repo)
    task = {"issue": N, "branch": BRANCH}
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "recover_uncertain_push", lambda task: True)
    monkeypatch.setattr(agent, "recover_pending_handover", lambda task: True)
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *a, **k: True)
    monkeypatch.setattr(agent, "at_released_head", lambda *a: True)
    monkeypatch.setattr(agent.finish_resolve, "integrated_head", lambda root, branch, h, r: h)

    def past_guard(number):
        raise PastGuard(number)
    monkeypatch.setattr(agent, "issue_comments", past_guard)
    return repo


def finish():
    return agent.cmd_finish(agent.build_parser().parse_args(
        ["finish", "--done", "landed", "--next", "none", "--verification", "not run (unverified)"]))


def test_other_tickets_refs_on_the_tracking_issue_do_not_block_finish(worker, capsys):
    """Red before #3519: exit 3 'issue #3492 advanced at …' for #3493's shipment."""
    ship_lane(worker, 3493, f"fix: paths lint (Refs #3493 #{N})", "other.txt")
    ship_lane(worker, 699, f"test: convert source tests (Refs #699 #{N})", "third.txt")
    with pytest.raises(PastGuard):
        finish()
    assert "advanced at" not in capsys.readouterr().out


def test_a_successor_shipment_on_the_same_ticket_still_blocks(worker, capsys):
    ship_lane(worker, 3493, f"fix: paths lint (Refs #3493 #{N})", "other.txt")
    side = ship_lane(worker, N, f"test: successor work (Refs #{N})", "successor.txt")
    assert finish() == 3
    out = capsys.readouterr().out
    assert f"issue #{N} advanced at" in out
    assert side[:12] in out or git(worker, "rev-parse", "origin/develop")[:12] in out


def test_another_lane_that_closes_the_ticket_still_blocks(worker, capsys):
    ship_lane(worker, 3493, f"fix: last ratchet (Refs #3493 #{N})", "other.txt", closes=f"Fixes #{N}")
    assert finish() == 3
    assert f"issue #{N} advanced at" in capsys.readouterr().out


def test_an_unattributed_commit_mentioning_the_ticket_still_blocks(worker, capsys):
    (worker / "direct.txt").write_text("x", encoding="utf-8")
    git(worker, "checkout", "-q", "develop")
    git(worker, "add", "direct.txt")
    git(worker, "commit", "-qm", f"newer work (Refs #{N})")
    git(worker, "push", "-q", "origin", "develop")
    git(worker, "checkout", "-q", BRANCH)
    assert finish() == 3
    assert f"issue #{N} advanced at" in capsys.readouterr().out
