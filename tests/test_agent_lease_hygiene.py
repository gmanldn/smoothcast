"""Lease hygiene: own-lease release after merge, stale-lease prune/board, ship race guidance.

Headless: real throwaway git repos for ancestry, stubbed GitHub. No network, no sleeps.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent
from test_agent_coordination import NOW, marker_comment

ISSUE = 77


def run(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=a@b.c", "-c", "user.name=t", *args], cwd=cwd,
                          capture_output=True, text=True, check=True).stdout.strip()


class Env:
    """A tmp repo whose `develop` plays origin/develop, plus agent worktrees outside it."""

    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / "repo"
        self.root.mkdir()
        run(self.root, "init", "-q", "-b", "develop")
        (self.root / "a.txt").write_text("a")
        run(self.root, "add", "a.txt")
        run(self.root, "commit", "-qm", "base")
        self.base = run(self.root, "rev-parse", "HEAD")
        self.pool = tmp_path / "pool"
        self.pool.mkdir()
        self.released: list[tuple[int, str | None]] = []
        monkeypatch.setattr(agent, "ROOT", self.root)
        monkeypatch.setattr(agent, "utcnow", lambda: NOW)
        monkeypatch.setattr(agent, "release", self._release)

    def _release(self, number, note, as_agent=None):
        self.released.append((number, as_agent))

    def worktree(self, agent_id="agent-me", issue=ISSUE, merged=True, source_head=None,
                 task_extra=None, write_task=True):
        """Create smoothcast-issue-N worktree; `merged` commits work that then lands on develop."""
        path = self.pool / f"smoothcast-issue-{issue}-{agent_id}"
        run(self.root, "worktree", "add", "-q", "--detach", str(path), "develop")
        source = source_head or run(path, "rev-parse", "HEAD")
        if merged:
            (path / "work.txt").write_text(agent_id)
            run(path, "add", "work.txt")
            run(path, "commit", "-qm", f"work {agent_id} (Refs #{issue})")
            run(self.root, "merge", "-q", "--no-ff", "-m", "merge", run(path, "rev-parse", "HEAD"))
        gitdir = Path(run(path, "rev-parse", "--absolute-git-dir"))
        gitdir.joinpath("sc-agent-id").write_text(agent_id + "\n")
        if write_task:
            task = {"issue": issue, "files": ["scripts/agent.py"], "source_head": source,
                    "branch": f"sc/issue-{issue}-x", **(task_extra or {})}
            gitdir.joinpath("sc-agent-task.json").write_text(json.dumps(task))
        return path

    def claim(self, issue, who, minutes_ago=30):
        return agent.active_claims(agent.parse_events(
            [marker_comment(1, issue, minutes_ago, who, ["scripts/agent.py"])]), NOW)[0]


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


# ---------------------------------------------------------------- stale detection
def test_merged_clean_own_lease_is_stale(env):
    path = env.worktree()
    assert agent.stale_lease_reason(path, env.claim(ISSUE, "agent-me"), "develop")


@pytest.mark.parametrize("case", ["other_agent", "dirty", "untracked", "fresh", "unmerged", "pending_pr",
                                  "pending_push", "pending_handover", "no_task", "recent_beat",
                                  "wrong_issue"])
def test_every_guard_keeps_the_lease(env, case):
    holder, minutes, issue = "agent-me", 30, ISSUE
    kw = {}
    if case == "fresh":  # freshly started: HEAD equals develop and equals source_head
        path = env.worktree(merged=False)
    elif case == "unmerged":
        path = env.worktree(merged=False)
        (path / "w.txt").write_text("x")
        run(path, "add", "w.txt")
        run(path, "commit", "-qm", "wip")
    elif case == "no_task":
        path = env.worktree(write_task=False)
    elif case.startswith("pending_"):
        path = env.worktree(task_extra={case: {"sha": "a" * 40}})
    elif case == "wrong_issue":
        path = env.worktree(task_extra={"issue": 999})
    else:
        path = env.worktree()
    if case == "other_agent":
        holder = "agent-someone-else"
    if case == "dirty":
        (path / "work.txt").write_text("edited")
    if case == "untracked":
        (path / "new.txt").write_text("n")
    if case == "recent_beat":
        minutes = 1
    assert agent.stale_lease_reason(path, env.claim(issue, holder, minutes), "develop", **kw) is None


def test_resumed_worktree_that_gets_new_source_head_is_protected_by_the_beat_grace(env):
    # start rewrites source_head to current develop on resume, so HEAD != source_head while
    # the agent has only just reclaimed: the fresh heartbeat must still protect it.
    path = env.worktree(source_head=env.base)
    assert agent.stale_lease_reason(path, env.claim(ISSUE, "agent-me", 2), "develop") is None


# ---------------------------------------------------------------- prune / board
def _claims(*pairs):
    return [marker_comment(i + 1, ISSUE, 30, who, ["scripts/agent.py"]) for i, who in enumerate(pairs)]


def test_release_stale_leases_releases_only_the_worktrees_own_id(env):
    env.worktree("agent-me")
    claims = agent.active_claims(agent.parse_events(_claims("agent-me", "agent-foreign")), NOW)
    released = agent.release_stale_leases(claims, "develop", here=Path("/nonexistent"))
    assert env.released == [(ISSUE, "agent-me")]
    assert [r[1] for r in released] == ["agent-me"]


def test_foreign_live_lease_on_same_issue_is_never_touched_and_blocks_worktree_prune(env):
    env.worktree("agent-me")
    env.worktree("agent-other", merged=False)  # other agent's fresh worktree, same ticket
    claims = agent.active_claims(agent.parse_events(_claims("agent-other")), NOW)
    assert agent.release_stale_leases(claims, "develop", here=Path("/nonexistent")) == []
    assert env.released == []


def test_release_failure_is_reported_and_does_not_abort_the_sweep(env, capsys):
    env.worktree("agent-me")
    env.worktree("agent-two", issue=88)

    def boom(number, note, as_agent=None):
        if number == ISSUE:
            raise agent.td.DigestError("github down")
        env.released.append((number, as_agent))

    agent.release = boom
    claims = agent.active_claims(agent.parse_events(
        _claims("agent-me") + [marker_comment(9, 88, 30, "agent-two", ["x.py"])]), NOW)
    released = agent.release_stale_leases(claims, "develop", here=Path("/nonexistent"))
    assert env.released == [(88, "agent-two")] and [r[0] for r in released] == [88]
    assert "github down" in capsys.readouterr().out


def test_dry_run_releases_nothing_but_reports(env):
    env.worktree("agent-me")
    claims = agent.active_claims(agent.parse_events(_claims("agent-me")), NOW)
    found = agent.release_stale_leases(claims, "develop", here=Path("/nonexistent"), dry_run=True)
    assert env.released == [] and len(found) == 1


def test_calling_worktree_is_never_released_by_prune(env):
    path = env.worktree("agent-me")
    claims = agent.active_claims(agent.parse_events(_claims("agent-me")), NOW)
    assert agent.release_stale_leases(claims, "develop", here=path.resolve()) == []


def test_cmd_prune_reclaims_the_worktree_after_releasing_its_stale_lease(env, monkeypatch, capsys):
    path = env.worktree("agent-me")
    monkeypatch.setattr(agent, "recent_comments", lambda: _claims("agent-me"))
    monkeypatch.setattr(agent, "git", lambda *a, **k: run(env.root, *a) if a[0] != "fetch" else "")
    monkeypatch.chdir(env.root)
    run(env.root, "update-ref", "refs/remotes/origin/develop", "develop")
    assert agent.cmd_prune(SimpleNamespace(dry_run=False)) == 0
    assert env.released == [(ISSUE, "agent-me")]
    assert not path.exists()
    assert "released stale lease" in capsys.readouterr().out


def test_board_flags_stale_but_held_leases(env, monkeypatch, capsys, no_live_pull_requests):
    env.worktree("agent-me")
    monkeypatch.setattr(agent, "recent_comments", lambda: _claims("agent-me"))
    monkeypatch.setattr(agent, "hot_files", lambda *a, **k: set())
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-board")
    run(env.root, "update-ref", "refs/remotes/origin/develop", "develop")
    agent.cmd_board(SimpleNamespace())
    out = capsys.readouterr().out
    assert "STALE" in out and "agent.py prune" in out
    assert env.released == []  # board is read-only


# ---------------------------------------------------------------- release after merge
def _task(env, path, **extra):
    task = json.loads(Path(run(path, "rev-parse", "--absolute-git-dir"), "sc-agent-task.json").read_text())
    task.update(extra)
    return task


def test_release_after_merge_releases_own_lease_and_records_head(env, monkeypatch):
    path = env.worktree("agent-me")
    monkeypatch.chdir(path)
    monkeypatch.setattr(agent, "ROOT", path)
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-me")
    saved = []
    monkeypatch.setattr(agent, "persist_private_task", lambda t: saved.append(dict(t)) or True)
    run(path, "update-ref", "refs/remotes/origin/develop", "develop")
    task = _task(env, path)
    assert agent.release_after_merge(task) is True
    assert env.released == [(ISSUE, "agent-me")]
    head = run(path, "rev-parse", "HEAD")
    assert task["released_head"] == head and saved[-1]["released_head"] == head


@pytest.mark.parametrize("extra", [{"pending_pr": {"sha": "a" * 40}}, {"pending_handover": {}},
                                   {"pending_push": {}}])
def test_release_after_merge_refuses_with_pending_receipt(env, monkeypatch, extra):
    path = env.worktree("agent-me")
    monkeypatch.setattr(agent, "ROOT", path)
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-me")
    run(path, "update-ref", "refs/remotes/origin/develop", "develop")
    assert agent.release_after_merge(_task(env, path, **extra)) is False
    assert env.released == []


def test_release_after_merge_refuses_unmerged_head(env, monkeypatch):
    path = env.worktree("agent-me", merged=False)
    (path / "w.txt").write_text("x")
    run(path, "add", "w.txt")
    run(path, "commit", "-qm", "wip")
    monkeypatch.setattr(agent, "ROOT", path)
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-me")
    run(path, "update-ref", "refs/remotes/origin/develop", "develop")
    assert agent.release_after_merge(_task(env, path)) is False
    assert env.released == []


def test_release_failure_never_fails_ship_and_records_nothing(env, monkeypatch, capsys):
    path = env.worktree("agent-me")
    monkeypatch.setattr(agent, "ROOT", path)
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-me")
    saved = []
    monkeypatch.setattr(agent, "persist_private_task", lambda t: saved.append(t) or True)
    run(path, "update-ref", "refs/remotes/origin/develop", "develop")

    def boom(*a, **k):
        raise agent.td.DigestError("offline")

    monkeypatch.setattr(agent, "release", boom)
    task = _task(env, path)
    assert agent.release_after_merge(task) is False
    assert "released_head" not in task and saved == []
    assert "offline" in capsys.readouterr().out


def test_ship_resume_success_path_releases(env, monkeypatch):
    """cmd_ship's integrated-pending-PR resume returns 0: the hook must fire exactly then."""
    calls = []
    task = {"issue": ISSUE, "branch": "sc/issue-77-x", "pending_pr": {"sha": "a" * 40}}
    monkeypatch.setattr(agent, "primary_checkout_refusal", lambda: "")
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *a, **k: "sc/issue-77-x" if a[0] == "branch" else "")
    monkeypatch.setattr(agent, "resume_pending_shipment", lambda t: 0)
    monkeypatch.setattr(agent, "release_after_merge", lambda t: calls.append(t) or True)
    assert agent.cmd_ship(agent.build_parser().parse_args(["ship"])) == 0
    assert calls == [task]
    calls.clear()
    monkeypatch.setattr(agent, "resume_pending_shipment", lambda t: 7)
    assert agent.cmd_ship(agent.build_parser().parse_args(["ship"])) == 7
    assert calls == []


# ---------------------------------------------------------------- finish after release
def _finish_env(env, monkeypatch, released_head, head_on_develop=True):
    path = env.worktree("agent-me")
    monkeypatch.setattr(agent, "ROOT", path)
    monkeypatch.setattr(agent, "agent_id", lambda: "agent-me")
    run(path, "update-ref", "refs/remotes/origin/develop", "develop")
    head = run(path, "rev-parse", "HEAD")
    branch = "sc/issue-77-x"
    run(path, "checkout", "-q", "-B", branch)
    task = {"issue": ISSUE, "branch": branch, "released_head": head if released_head else "0" * 40}
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *a, **k: "" if a[0] == "fetch" else run(path, *a))
    monkeypatch.setattr(agent, "ticket_commits", lambda n, rev="origin/develop": [head])
    seen = {"claim": 0, "release": 0}
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda t, *_a, **_k: seen.__setitem__("claim", seen["claim"] + 1) or False)
    monkeypatch.setattr(agent, "release", lambda *a, **k: seen.__setitem__("release", seen["release"] + 1))
    monkeypatch.setattr(agent, "issue_comments", lambda n: [])
    monkeypatch.setattr(agent, "gh", lambda *a, **k: {"id": 5})
    monkeypatch.setattr(agent, "reclaim_issue_worktrees", lambda n: None)
    return seen


def _finish():
    return agent.cmd_finish(agent.build_parser().parse_args(
        ["finish", "--done", "landed", "--next", "none", "--verification", "x"]))


def test_finish_skips_claim_check_at_the_released_head_even_if_another_agent_took_the_files(env, monkeypatch):
    seen = _finish_env(env, monkeypatch, released_head=True)  # ensure_live_task_claim would say False
    assert _finish() == 0
    assert seen == {"claim": 0, "release": 0}  # no re-claim, no duplicate release


def test_finish_still_checks_the_claim_when_head_is_not_the_released_head(env, monkeypatch):
    seen = _finish_env(env, monkeypatch, released_head=False)
    assert _finish() == 3
    assert seen["claim"] == 1


# ---------------------------------------------------------------- remote race guidance
def commits(*rows):
    return [{"sha": f"{i:040x}", "subject": s, "body": b} for i, (s, b) in enumerate(rows, 1)]


PATCH = "chore(version): advance shipment PATCH [sc-auto-patch]"


def test_race_with_only_own_generated_and_source_commits_is_benign():
    benign, lines = agent.remote_divergence_report(
        "sc/issue-77-x", "ab" * 20, commits((PATCH, ""), ("fix: thing (Refs #77)", "")), ISSUE)
    text = "\n".join(lines)
    assert benign is True
    assert "rebase race, own branch" in text


@pytest.mark.parametrize("rows", [
    [("fix: other ticket (Refs #78)", "")],
    [(PATCH, ""), ("wip: unrelated", "")],
    [("fix: mentions #770 not us", "")],
    [],
])
def test_foreign_or_unexplained_remote_commits_are_not_benign(rows):
    benign, lines = agent.remote_divergence_report("sc/issue-77-x", "ab" * 20, commits(*rows), ISSUE)
    assert benign is False
    assert "rebase race, own branch" not in "\n".join(lines)


def test_guidance_prints_exact_safe_next_steps_and_never_forces_on_its_own():
    sha = "cd" * 20
    _, lines = agent.remote_divergence_report("sc/issue-77-x", sha, commits((PATCH, "")), ISSUE)
    text = "\n".join(lines)
    assert "git log --oneline HEAD..origin/sc/issue-77-x" in text
    assert "git rebase origin/develop" in text
    assert f"git push --force-with-lease=refs/heads/sc/issue-77-x:{sha} origin HEAD:refs/heads/sc/issue-77-x" in text
    assert "--force " not in text and not text.rstrip().endswith("--force")


def test_non_benign_report_withholds_the_force_command():
    sha = "cd" * 20
    _, lines = agent.remote_divergence_report("sc/issue-77-x", sha,
                                              commits(("fix: other (Refs #9)", "")), ISSUE)
    text = "\n".join(lines)
    assert "force-with-lease" not in text
    assert "do not overwrite" in text.lower()
