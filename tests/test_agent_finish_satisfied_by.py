"""#8712: a ticket satisfied by a commit that never names it can still be evidenced.

Offline: temporary repos, GitHub stubbed.
"""
from __future__ import annotations

import pytest

from test_agent_finish_shared_tracking import git, ship_lane
from test_agent_lifecycle import agent

N = 4100
BRANCH = f"sc/issue-{N}-abc123"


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
    evidence = ship_lane(repo, 77, "fix: other ticket's work", "other.txt")
    git(repo, "checkout", "-q", "-B", BRANCH, evidence)
    monkeypatch.setattr(agent, "ROOT", repo)
    task = {"issue": N, "branch": BRANCH}
    posted: list[str] = []

    def gh(*args):
        posted.extend(a.removeprefix("body=") for a in args if a.startswith("body="))
        return {"id": 1}

    monkeypatch.setattr(agent, "gh", gh)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)
    monkeypatch.setattr(agent, "recover_uncertain_push", lambda task: True)
    monkeypatch.setattr(agent, "recover_pending_handover", lambda task: True)
    monkeypatch.setattr(agent, "at_released_head", lambda *a: True)
    monkeypatch.setattr(agent.finish_resolve, "integrated_head", lambda root, branch, h, r: h)
    monkeypatch.setattr(agent, "issue_comments", lambda number: [])
    monkeypatch.setattr(agent, "load_issue",
                        lambda number: {"state": "open", "title": "t", "body": "b"})
    monkeypatch.setattr(agent, "reclaim_issue_worktrees", lambda number: None)
    return repo, evidence, posted


def finish(*extra):
    return agent.cmd_finish(agent.build_parser().parse_args(
        ["finish", "--done", "already there", "--next", "none", "--checklist", "c",
         "--tests", "tests/test_x.py::test_y", "--verification", "not run (unverified)", *extra]))


def ready(body: str, tip: str, monkeypatch):
    comment = {"id": 1, "body": body, "author_association": "OWNER"}
    monkeypatch.setattr(agent, "issue_comments", lambda number: [comment])
    return agent._closure_ready(N, tip)


def test_unnamed_ticket_is_still_refused_without_the_flag(worker, capsys):
    _repo, _evidence, posted = worker
    assert finish("--defer-close") == 2
    assert "--satisfied-by" in capsys.readouterr().out
    assert not posted


def test_receipt_is_accepted_until_a_commit_names_the_ticket(worker, monkeypatch):
    repo, evidence, posted = worker
    assert finish("--defer-close", "--satisfied-by", evidence) == 0
    body = posted[0]
    tip = git(repo, "rev-parse", "origin/develop")
    assert ready(body, tip, monkeypatch) == (evidence, body)
    later = ship_lane(repo, N, f"fix: reopened work (Refs #{N})", "later.txt")
    tip = git(repo, "rev-parse", "origin/develop")
    assert later and ready(body, tip, monkeypatch) is None


def test_evidence_commit_must_be_on_develop(worker):
    repo, _evidence, posted = worker
    git(repo, "commit", "-q", "--allow-empty", "-m", "local only")
    local = git(repo, "rev-parse", "HEAD")
    assert finish("--defer-close", "--satisfied-by", local) == 2
    assert not posted


@pytest.mark.parametrize("extra", (["--satisfied-by", "abc123", "--defer-close"],
                                   ["--satisfied-by", "a" * 40]))
def test_flag_needs_a_full_sha_and_a_closure_mode(worker, extra):
    assert finish(*extra) == 2
    assert not worker[2]
