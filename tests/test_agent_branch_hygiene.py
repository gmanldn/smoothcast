"""#2961/#2816: ticket branches never track origin/develop; sync and tidy are safe."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent


def g(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=check).stdout.strip()


def commit(repo, name):
    (repo / name).write_text(name)
    g(repo, "add", ".")
    g(repo, "commit", "-qm", name)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    origin, owner = tmp_path / "o.git", tmp_path / "owner"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(owner)], check=True, capture_output=True)
    g(owner, "checkout", "-q", "-B", "develop")
    commit(owner, "a")
    g(owner, "push", "-q", "origin", "develop")
    monkeypatch.setattr(agent, "ROOT", owner)
    monkeypatch.setattr(agent, "git", lambda *a, check=True: g(owner, *a, check=check) + "\n")
    return owner


def test_worktree_add_no_track_leaves_no_upstream(rig, tmp_path):
    g(rig, "worktree", "add", "--no-track", "-b", "sc/issue-1-x", str(tmp_path / "wt"), "origin/develop")
    assert g(rig, "config", "--get", "branch.sc/issue-1-x.merge", check=False) == ""
    src = Path(agent.__file__).read_text()
    assert '"worktree", "add", "--no-track", "-b", branch' in src


def test_tidy_dry_run_changes_nothing_and_apply_is_scoped(rig, tmp_path, capsys):
    # merged, worktree-less ticket branch tracking origin/develop
    g(rig, "branch", "sc/issue-1-merged", "origin/develop")
    g(rig, "branch", "--set-upstream-to=origin/develop", "sc/issue-1-merged")
    # unmerged ticket branch tracking origin/develop
    g(rig, "checkout", "-q", "-b", "sc/issue-2-open", "origin/develop")
    g(rig, "branch", "--set-upstream-to=origin/develop", "sc/issue-2-open")
    commit(rig, "b")
    # merged but checked out in a worktree
    g(rig, "branch", "sc/issue-3-wt", "origin/develop")
    g(rig, "worktree", "add", "-q", str(tmp_path / "wt"), "sc/issue-3-wt")
    # protected, merged, non-ticket branches
    for name in ("backup-1", "owner-wip-1", "release/1.0", "feature"):
        g(rig, "branch", name, "origin/develop")
    g(rig, "checkout", "-q", "develop")
    before = g(rig, "for-each-ref", "refs/heads")
    assert agent.cmd_tidy(type("A", (), {"apply": False})()) == 0
    out = capsys.readouterr().out
    assert "would delete merged branch sc/issue-1-merged" in out
    assert "would unset upstream origin/develop on sc/issue-2-open" in out
    assert g(rig, "for-each-ref", "refs/heads") == before
    assert agent.cmd_tidy(type("A", (), {"apply": True})()) == 0
    heads = g(rig, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()
    assert "sc/issue-1-merged" not in heads
    for kept in ("sc/issue-2-open", "sc/issue-3-wt", "backup-1", "owner-wip-1", "release/1.0",
                 "feature", "develop"):
        assert kept in heads
    assert g(rig, "config", "--get", "branch.sc/issue-2-open.merge", check=False) == ""


def test_sync_command_fast_forwards_owner_and_keeps_guards(rig, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("SMOOTHCAST_NO_OWNER_SYNC", raising=False)
    monkeypatch.setattr(agent, "owner_checkout", lambda: rig)
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "o.git"), str(other)], check=True, capture_output=True)
    commit(other, "b")
    g(other, "push", "-q", "origin", "develop")
    assert agent.cmd_sync(None) == 0
    assert "owner develop fast-forwarded" in capsys.readouterr().out
    assert (rig / "b").exists()
    # dirty tree is left alone
    commit(other, "c")
    g(other, "push", "-q", "origin", "develop")
    (rig / "a").write_text("dirty")
    assert agent.cmd_sync(None) == 0
    assert "local changes" in capsys.readouterr().out
    assert not (rig / "c").exists()


def test_sync_quietly_never_raises_and_can_be_disabled(monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_NO_OWNER_SYNC", "1")
    assert agent.sync_owner_quietly() == "owner sync disabled"
    monkeypatch.delenv("SMOOTHCAST_NO_OWNER_SYNC")
    def boom(): raise OSError("x")
    monkeypatch.setattr(agent, "owner_checkout", boom)
    assert "skipped" in agent.sync_owner_quietly()


def test_lifecycle_commands_call_owner_sync():
    src = Path(agent.__file__).read_text()
    assert "return _cmd_ship(a)" in src.split("def cmd_ship(", 1)[1].split("\ndef ", 1)[0]
    for fn in ("cmd_start", "_cmd_ship", "cmd_finish"):
        body = src.split(f"def {fn}(", 1)[1].split("\ndef ", 1)[0]
        assert "sync_owner_quietly()" in body, fn
