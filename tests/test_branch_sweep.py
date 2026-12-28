"""Orphaned remote branch sweep (#7062), proved against throwaway git repos."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import branch_sweep as bs

DAY = 86400


def git(cwd: Path, *args: str, env: dict | None = None) -> str:
    import os
    e = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e",
         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e", **(env or {})}
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=e)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def commit(cwd: Path, name: str, text: str, msg: str, when: float | None = None) -> str:
    (cwd / name).write_text(text)
    git(cwd, "add", name)
    env = {}
    if when is not None:
        stamp = f"{int(when)} +0000"
        env = {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    git(cwd, "commit", "-q", "-m", msg, env=env)
    return git(cwd, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(origin)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True,
                   capture_output=True)
    git(work, "checkout", "-q", "-b", "develop")
    commit(work, "base.txt", "0", "base")
    git(work, "push", "-q", "origin", "develop")
    return work


def branch(work: Path, name: str, *edits: tuple[str, str, str], when: float | None = None) -> str:
    git(work, "checkout", "-q", "-b", name, "develop")
    sha = ""
    for f, t, m in edits:
        sha = commit(work, f, t, m, when)
    git(work, "push", "-q", "origin", name)
    git(work, "checkout", "-q", "develop")
    return sha


def verdicts(work: Path, **kw) -> dict[str, bs.Verdict]:
    git(work, "fetch", "-q", "--prune", "origin")
    return {v.branch: v for v in bs.sweep(str(work), **kw)}


def test_remote_default_branch_symref_is_not_misreported_as_a_branch(world):
    git(world, "fetch", "-q", "origin")
    git(world, "remote", "set-head", "origin", "develop")

    heads = bs.remote_heads(str(world))

    assert "origin" not in heads
    assert heads["HEAD"] == git(world, "rev-parse", "refs/remotes/origin/develop")
    got = {v.branch: v for v in bs.sweep(str(world))}
    assert got["HEAD"].kind == "protected"
    assert bs.delete(str(world), list(got.values()), apply=True) == []


def test_merged_branch_is_delete_safe(world):
    branch(world, "sc/issue-1-a", ("a.txt", "1", "feat a"))
    git(world, "merge", "-q", "--ff-only", "sc/issue-1-a")
    git(world, "push", "-q", "origin", "develop")
    assert verdicts(world)["sc/issue-1-a"].kind == "merged"


def test_rebased_equivalent_is_applied_not_unique(world):
    """Serial integration rewrites commit ids; patch ids still match."""
    branch(world, "sc/issue-2-b", ("b.txt", "2", "feat b"))
    commit(world, "other.txt", "x", "unrelated develop movement")
    git(world, "cherry-pick", "origin/sc/issue-2-b")
    git(world, "push", "-q", "origin", "develop")
    v = verdicts(world)["sc/issue-2-b"]
    assert v.kind == "applied"


def test_squash_equivalent_single_commit_is_applied(world):
    branch(world, "sc/issue-3-c", ("c.txt", "3", "feat c"))
    git(world, "merge", "-q", "--squash", "origin/sc/issue-3-c")
    git(world, "commit", "-q", "-m", "squashed c")
    git(world, "push", "-q", "origin", "develop")
    assert verdicts(world)["sc/issue-3-c"].kind == "applied"


def test_version_bump_residue_has_no_authored_work(world):
    branch(world, "sc/issue-4-d", ("v.txt", "1", "chore(version): advance shipment PATCH [sc-auto-patch]"))
    v = verdicts(world)["sc/issue-4-d"]
    assert (v.kind, v.unique_commits) == ("residue", 1)


def test_stale_unique_work_is_flagged_for_rescue_and_never_deleted(world):
    branch(world, "sc/issue-5-e", ("e.txt", "5", "fix: real work"),
           when=time.time() - 9 * DAY)
    v = verdicts(world)["sc/issue-5-e"]
    assert v.kind == "stale-unique" and v.unique_commits == 1
    assert bs.delete(str(world), [v], apply=True) == []
    assert "sc/issue-5-e" in bs.remote_heads(str(world))


def test_fresh_unique_inside_ttl(world):
    branch(world, "sc/issue-6-f", ("f.txt", "6", "fix: wip"), when=time.time() - 2 * DAY)
    assert verdicts(world)["sc/issue-6-f"].kind == "fresh-unique"


def test_grace_period_protects_just_pushed_work(world):
    branch(world, "sc/issue-7-g", ("g.txt", "7", "fix: pushing now"))
    assert verdicts(world, ttl_days=0)["sc/issue-7-g"].kind == "live"


def test_open_pr_branch_is_live_even_when_old(world):
    branch(world, "sc/issue-8-h", ("h.txt", "8", "fix: pr"), when=time.time() - 20 * DAY)
    v = verdicts(world, open_pr_branches=frozenset({"sc/issue-8-h"}))["sc/issue-8-h"]
    assert v.kind == "live"


@pytest.mark.parametrize("name", ["develop", "main", "test", "release/2.8", "backup-x", "owner-wip-1"])
def test_protected_names_are_never_swept(world, name):
    branch(world, name, ("p.txt", name, "chore(version): bump")) if name != "develop" else None
    got = verdicts(world)
    assert got[name].kind == "protected"
    assert bs.delete(str(world), list(got.values()), apply=True).count(name) == 0


def test_delete_removes_only_safe_kinds_and_dry_run_changes_nothing(world):
    branch(world, "sc/issue-9-i", ("i.txt", "9", "chore(version): bump"))
    branch(world, "sc/issue-10-j", ("j.txt", "10", "fix: keep me"), when=time.time() - 9 * DAY)
    got = list(verdicts(world).values())
    assert bs.delete(str(world), got) == ["sc/issue-9-i"]  # dry run
    assert "sc/issue-9-i" in bs.remote_heads(str(world))
    assert bs.delete(str(world), got, apply=True) == ["sc/issue-9-i"]
    git(world, "fetch", "-q", "--prune", "origin")
    heads = bs.remote_heads(str(world))
    assert "sc/issue-9-i" not in heads and "sc/issue-10-j" in heads


def test_changed_tip_race_survives_the_lease(world):
    """A push between classification and delete must not be lost."""
    branch(world, "sc/issue-11-k", ("k.txt", "11", "chore(version): bump"))
    got = list(verdicts(world).values())
    git(world, "checkout", "-q", "sc/issue-11-k")
    commit(world, "k2.txt", "late", "fix: real work arrives late")
    git(world, "push", "-q", "origin", "sc/issue-11-k")
    git(world, "checkout", "-q", "develop")
    git(world, "fetch", "-q", "--prune", "origin")
    assert bs.delete(str(world), got, apply=True) == []
    assert "sc/issue-11-k" in bs.remote_heads(str(world))


def test_unreadable_history_is_preserved(world, monkeypatch):
    branch(world, "sc/issue-12-l", ("l.txt", "12", "fix: x"), when=time.time() - 9 * DAY)
    real = bs._git

    def broken(repo, *args):
        if args and args[0] == "cherry":
            return subprocess.CompletedProcess(args, 1, "", "boom")
        return real(repo, *args)

    monkeypatch.setattr(bs, "_git", broken)
    assert verdicts(world)["sc/issue-12-l"].kind == "live"


def test_stats_counts_and_ages(world):
    branch(world, "sc/issue-13-m", ("m.txt", "13", "fix: m"), when=time.time() - 8 * DAY)
    branch(world, "sc/issue-14-n", ("n.txt", "14", "fix: n"), when=time.time() - 10 * DAY)
    s = bs.stats(list(verdicts(world).values()))["stale-unique"]
    assert s["count"] == 2 and s["max_age_days"] >= 9.9 and s["unique_commits"] == 2


def test_cli_report_json_and_delete_dry_run(world, capsys, monkeypatch):
    monkeypatch.setattr(bs, "open_pr_heads", lambda: frozenset())
    branch(world, "sc/issue-15-o", ("o.txt", "15", "chore(version): bump"))
    assert bs.main(["report", "--repo", str(world), "--json"]) == 0
    assert '"residue"' in capsys.readouterr().out
    assert bs.main(["delete", "--repo", str(world)]) == 0
    assert "would delete 1" in capsys.readouterr().out
