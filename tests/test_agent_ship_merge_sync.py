"""#2988/#2816: ship syncs by MERGE, adopts a pushed remote tip, recovers without force.

Hermetic: temporary bare origin plus two clones; no network, no GUI.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

BRANCH = "sc/issue-2988-test"


def run(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(cwd, name, text="x\n", msg=None):
    (Path(cwd) / name).write_text(text)
    run(cwd, "add", name)
    run(cwd, "commit", "-qm", msg or f"add {name}")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    run(tmp_path, "init", "-q", "--bare", "-b", "develop", str(origin))
    work = tmp_path / "work"
    run(tmp_path, "clone", "-q", str(origin), str(work))
    run(work, "config", "user.name", "t")
    run(work, "config", "user.email", "t@example.invalid")
    run(work, "checkout", "-q", "-b", "develop")
    (work / "src").mkdir()
    commit(work, "src/version.py", "MAJOR = 1\nMINOR = 0\nPATCH = 1\n")
    commit(work, "CHANGELOG.md", "log\n")
    run(work, "push", "-q", "origin", "develop")
    run(work, "checkout", "-q", "-b", BRANCH)
    other = tmp_path / "other"
    run(tmp_path, "clone", "-q", str(origin), str(other))
    run(other, "checkout", "-q", "develop")
    monkeypatch.setattr(agent, "ROOT", work)
    return work, other, origin


def advance_develop(other, name="dev.txt", version=None):
    commit(other, name)
    if version:
        (other / "src/version.py").write_text(version)
        run(other, "commit", "-qam", "bump")
    run(other, "push", "-q", "origin", "develop")
    run(agent.ROOT, "fetch", "-q", "origin")


def test_merge_keeps_pushed_commits_and_never_rewrites(repos):
    work, other, _ = repos
    commit(work, "mine.txt")
    run(work, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
    pushed = run(work, "rev-parse", "HEAD")
    advance_develop(other)
    ok, conflicted = agent.merge_origin_develop(2988)
    assert ok and conflicted == []
    run(work, "merge-base", "--is-ancestor", pushed, "HEAD")  # pushed commit still an ancestor
    run(work, "merge-base", "--is-ancestor", "origin/develop", "HEAD")
    assert len(run(work, "rev-list", "--parents", "-n1", "HEAD").split()) == 3  # a merge commit
    # the next push is a plain fast-forward (no force needed)
    run(work, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")


def test_generated_metadata_conflict_resolves_to_develop(repos):
    work, other, _ = repos
    commit(work, "mine.txt")
    (work / "src/version.py").write_text("MAJOR = 1\nMINOR = 0\nPATCH = 2\n")
    run(work, "commit", "-qam", "chore(version): advance shipment PATCH [sc-auto-patch]")
    advance_develop(other, version="MAJOR = 1\nMINOR = 0\nPATCH = 3\n")
    ok, _ = agent.merge_origin_develop(2988)
    assert ok
    assert (work / "src/version.py").read_text() == "MAJOR = 1\nMINOR = 0\nPATCH = 3\n"
    assert run(work, "diff", "--name-only", "origin/develop...HEAD") == "mine.txt"


def test_real_conflict_aborts_and_leaves_branch_untouched(repos):
    work, other, _ = repos
    commit(work, "same.txt", "mine\n")
    before = run(work, "rev-parse", "HEAD")
    commit(other, "same.txt", "theirs\n")
    run(other, "push", "-q", "origin", "develop")
    run(work, "fetch", "-q", "origin")
    ok, conflicted = agent.merge_origin_develop(2988)
    assert not ok and conflicted == ["same.txt"]
    assert run(work, "rev-parse", "HEAD") == before
    assert run(work, "status", "--porcelain") == ""
    assert "MERGE CONFLICT" in agent.merge_conflict_help(conflicted)


def test_adopt_remote_fast_forwards_when_remote_descends(repos):
    work, other, _ = repos
    commit(work, "mine.txt")
    run(work, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
    # simulate ship's generated commit landing on the remote but not the local branch
    run(other, "fetch", "-q", "origin")
    run(other, "checkout", "-q", "-b", "peer", f"origin/{BRANCH}")
    commit(other, "gen.txt", msg="chore(version): advance shipment PATCH [sc-auto-patch]")
    run(other, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
    tip = run(other, "rev-parse", "HEAD")
    state, remote = agent.remote_branch_tip(BRANCH)
    assert (state, remote) == ("ok", tip)
    assert agent.adopt_remote_branch(BRANCH, remote, 2988) is None
    assert run(work, "rev-parse", "HEAD") == tip


def test_true_divergence_reports_recover_and_recover_merges(repos, monkeypatch, capsys):
    work, other, _ = repos
    commit(work, "mine.txt")
    run(work, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
    run(other, "fetch", "-q", "origin")
    run(other, "checkout", "-q", "-b", "peer", f"origin/{BRANCH}")
    commit(other, "remote-only.txt")
    run(other, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")
    commit(work, "local-only.txt")
    local = run(work, "rev-parse", "HEAD")
    _, remote = agent.remote_branch_tip(BRANCH)
    assert agent.adopt_remote_branch(BRANCH, remote, 2988) == 5
    assert "agent.py recover 2988" in capsys.readouterr().out
    assert run(work, "rev-parse", "HEAD") == local  # nothing rewritten
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 2988, "branch": BRANCH})
    assert agent.cmd_recover(argparse.Namespace(number=2988)) == 0
    run(work, "merge-base", "--is-ancestor", local, "HEAD")
    run(work, "merge-base", "--is-ancestor", remote, "HEAD")
    run(work, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}")  # plain push now works


def test_recover_refuses_wrong_issue_and_dirty_tree(repos, monkeypatch):
    work, _, _ = repos
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 1, "branch": "sc/issue-1-x"})
    assert agent.cmd_recover(argparse.Namespace(number=2988)) == 2
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 2988, "branch": BRANCH})
    (work / "src/version.py").write_text("dirty\n")
    assert agent.cmd_recover(argparse.Namespace(number=2988)) == 2


def test_remote_branch_tip_states(repos):
    work, _, _ = repos
    assert agent.remote_branch_tip(BRANCH) == ("absent", "")
    run(work, "remote", "set-url", "origin", str(work / "nope.git"))
    assert agent.remote_branch_tip(BRANCH)[0] == "error"


def test_unconfirmed_push_is_verified_with_ls_remote(monkeypatch, tmp_path):
    """Push landed, ack lost, and the follow-up fetch did not update the tracking ref."""
    from test_agent_lifecycle import commit as lc_commit, github_pr, run as lc_run, seed_git, ticket
    monkeypatch.setenv("SC_WORKTREE_POOL", str(tmp_path / "worktrees"))
    monkeypatch.setattr(agent, "ensure_task_scope", lambda task, changed: True)
    monkeypatch.setattr(agent, "begin_ship_lease", lambda task, changed: True)
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {})
    monkeypatch.setattr(agent, "primary_checkout_refusal", lambda: "")
    remote, _seed, worker = seed_git(tmp_path)
    lc_commit(worker, "delivered.txt", "landed\n")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    integrate = github_pr(monkeypatch, worker, remote)
    source = lc_run(worker, "rev-parse", "HEAD")
    develop = lc_run(remote, "rev-parse", "develop")
    real_run = subprocess.run
    pushes, probes = [], []
    state = {"pushed": False}

    def lossy(command, **kwargs):
        if command[:2] == ["git", "push"]:
            assert real_run(command, **kwargs).returncode == 0
            state["pushed"] = True
            pushes.append(command)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="ack lost")
        if command[:2] == ["git", "fetch"] and state["pushed"]:
            real_run(["git", "update-ref", "-d", f"refs/remotes/origin/{task['branch']}"],
                     cwd=worker, capture_output=True)  # tracking ref stays stale
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if command[:2] == ["git", "ls-remote"] and state["pushed"]:
            probes.append(command)
        return real_run(command, **kwargs)

    monkeypatch.setattr(agent.subprocess, "run", lossy)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7  # ambiguous ACK: durable queued receipt
    assert task["pending_pr"]["sha"] == source
    assert lc_run(remote, "rev-parse", "develop") == develop
    assert agent.cmd_ship(args) == 7  # verify remote SHA; submit source-only PR
    assert len(pushes) == 1 and probes
    assert task["pending_pr"]["pr"] == 9
    assert lc_run(remote, "rev-parse", f"refs/heads/{task['branch']}") == source
    assert lc_run(remote, "rev-parse", "develop") == develop
    monkeypatch.setattr(agent.subprocess, "run", real_run)
    merge = integrate()
    assert agent.cmd_ship(args) == 0
    assert "pending_pr" not in task
    assert lc_run(worker, "rev-parse", "HEAD") == lc_run(worker, "rev-parse", "origin/develop") == merge
