"""P0 multi-agent lifecycle: isolated worktrees, races and durable handovers.

All Git tests use temporary repositories. No GUI, Chromecast, network or
personal checkout is touched. The local bare remote models origin/develop.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent

pytestmark = pytest.mark.usefixtures("no_live_pull_requests")
SOURCE_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolated_worktree_pool(monkeypatch, tmp_path):
    """Private worktrees always land in a temporary pool, never the user's home."""
    monkeypatch.setenv("SC_WORKTREE_POOL", str(tmp_path / "worktrees"))


@pytest.fixture(autouse=True)
def _scope_expansion_never_reaches_github(monkeypatch):
    """Lifecycle tests model pushes and handovers; the live-lease scope check is covered in
    test_agent_coordination.py and would otherwise call load_issue() on a half-faked payload."""
    monkeypatch.setattr(agent, "ensure_task_scope", lambda task, changed: True)
    monkeypatch.setattr(agent, "begin_ship_lease", lambda task, changed: True)


@pytest.fixture(autouse=True)
def _no_remote_pending_prs(monkeypatch):
    """Lifecycle tests fake the remote PR feed unless exercising that guard."""
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {})


@pytest.fixture(autouse=True)
def _clones_act_as_private_worktrees(request, monkeypatch):
    """Push-race tests model agents as plain clones; only the #688 test checks the guard."""
    if "primary_checkout" not in request.node.name:
        monkeypatch.setattr(agent, "primary_checkout_refusal", lambda: "")


@pytest.fixture(autouse=True)
def local_ship_tests(monkeypatch):
    """This file exercises ship's local test-run path (selection, attribution, deferral on a
    permit wait). Since #5669 that path is opt-in; the central default has its own file."""
    monkeypatch.setenv("SC_SHIP_LOCAL_TESTS", "1")


def run(cwd: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


def seed_git(tmp: Path) -> tuple[Path, Path, Path]:
    remote, seed = tmp / "remote.git", tmp / "seed"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    seed.mkdir()
    run(seed, "init", "-q")
    run(seed, "config", "user.email", "test@example.invalid")
    run(seed, "config", "user.name", "SmoothCast Test")
    run(seed, "checkout", "-qb", "develop")
    (seed / "src").mkdir()
    (seed / "scripts/ci").mkdir(parents=True)
    (seed / "src/version.py").write_text("MAJOR = 1\nMINOR = 2\nPATCH = 51\n")
    shutil.copy2(SOURCE_ROOT / "scripts/ci/check_version_history.py",
                 seed / "scripts/ci/check_version_history.py")
    (seed / "base.txt").write_text("base\n")
    run(seed, "add", ".")
    run(seed, "commit", "-qm", "baseline")
    run(seed, "remote", "add", "origin", str(remote))
    run(seed, "push", "-q", "-u", "origin", "develop")
    a, b = tmp / "agent-a", tmp / "agent-b"
    for name in (a, b):
        subprocess.run(["git", "clone", "-q", "-b", "develop", str(remote), str(name)],
                       check=True)
        run(name, "config", "user.email", "test@example.invalid")
        run(name, "config", "user.name", "SmoothCast Test")
    return remote, a, b


def commit(cwd: Path, filename: str, body: str) -> None:
    path = cwd / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    run(cwd, "add", filename)
    run(cwd, "commit", "-qm", f"test: {filename} (Refs #584)")


def ticket(clone: Path, number: int = 584, suffix: str = "aaaa1111") -> dict:
    """Check out this ticket's private branch and return its journal dict.

    Shipping is only ever allowed from an ``agent.py start`` private branch
    (``sc/issue-<n>-*``), so every lifecycle test models that contract.
    """
    branch = f"sc/issue-{number}-{suffix}"
    run(clone, "checkout", "-qb", branch)
    return {"issue": number, "files": [], "branch": branch}


def github_pr(monkeypatch, repo: Path, remote: Path, *, merge_message: str = ""):
    """Model queue admission and a *separate*, explicit coordinator merge.

    No GitHub operation from the worker integrates develop. The test calls the
    returned coordinator action only after the source-only PR is labelled.
    All Git objects and ancestry checks use the temporary bare remote.
    """
    task = agent.private_task()
    assert task is not None
    state = queue_pr(monkeypatch, remote, task)

    def integrate():
        assert state["creates"] == state["labels"] == 1
        assert state.get("merge") is None
        source = state["source"]
        branch = task["branch"]
        assert run(remote, "rev-parse", f"refs/heads/{branch}") == source
        coordinator = repo.parent / f"coordinator-{branch.replace('/', '-')}"
        subprocess.run(["git", "clone", "-q", "-b", "develop", str(remote),
                        str(coordinator)], check=True)
        run(coordinator, "config", "user.email", "merge@example.invalid")
        run(coordinator, "config", "user.name", "SmoothCast Coordinator")
        base = run(coordinator, "rev-parse", "HEAD")
        run(coordinator, "fetch", "-q", "origin", branch)
        run(coordinator, "checkout", "-qb", "allocation", base)
        run(coordinator, "merge", "--no-ff", "-qm", agent.INTEGRATION_MERGE, "FETCH_HEAD")
        head = agent.ship_patch.assign_shipment_patch(coordinator, base)
        run(coordinator, "push", "-q", "origin", f"HEAD:{branch}")
        run(coordinator, "checkout", "-q", "develop")
        run(coordinator, "merge", "--no-ff", "-qm",
            merge_message or f"Merge queued PR (Refs #{task['issue']})", head)
        merge = run(coordinator, "rev-parse", "HEAD")
        run(coordinator, "push", "-q", "origin", "develop")
        state.update(head=head, merge=merge)
        return merge

    return integrate


def queue_pr(monkeypatch, remote, task):
    """Offline GitHub queue seam; never allocate PATCH or merge develop."""
    state = {"creates": 0, "labels": 0, "source": None}
    branch = task["branch"]

    def fake(*args):
        cmd = args[:2]
        if cmd == ("pr", "list"):
            payload = ([{"number": 9, "headRefOid": state["source"]}]
                       if state["creates"] else [])
        elif cmd == ("pr", "create"):
            receipt = agent.private_task()["pending_pr"]
            source = receipt["sha"]
            assert receipt["queued"] is True
            assert run(remote, "rev-parse", f"refs/heads/{branch}") == source
            state.update(creates=state["creates"] + 1, source=source)
            # The label is applied atomically by create; the edit stays a fallback.
            if "--label" in args and args[args.index("--label") + 1] == agent.QUEUE_LABEL:
                state["labels"] += 1
                state["label_on_create"] = True
            return subprocess.CompletedProcess(args, 0, "https://example.invalid/pull/9", "")
        elif cmd == ("pr", "view"):
            payload = {"number": 9, "headRefName": branch, "headRefOid": state["source"],
                       "baseRefName": "develop", "isCrossRepository": False, "isDraft": False,
                       "state": "MERGED" if state.get("merge") else "OPEN", "autoMergeRequest": None,
                       "labels": [{"name": agent.QUEUE_LABEL}] if state["labels"] else []}
            if state.get("merge"):
                payload.update(headRefOid=state["head"], mergeCommit={"oid": state["merge"]})
        elif cmd == ("pr", "edit"):
            assert agent.private_task()["pending_pr"]["pr"] == 9
            state["labels"] += 1
            state["edits"] = state.get("edits", 0) + 1
            return subprocess.CompletedProcess(args, 0, "", "")
        else:
            pytest.fail(f"unexpected queue operation: {args}")
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")

    monkeypatch.setattr(agent, "gh_cli", fake)
    monkeypatch.setattr(agent, "complete_ticket_pr", lambda *a: pytest.fail("classic merge"))
    return state


def test_issue_packet_is_bounded_and_keeps_last_handover():
    comments = [{"id": 1, "created_at": "2026-11-20T00:00:00Z",
                 "body": "Progress: old\nHandover: old"},
                {"id": 3, "created_at": "2026-11-21T00:00:00Z",
                 "body": "Progress: latest\nHandover: one remaining test"}]
    packet = agent.issue_context_packet(
        584, {"title": "Coordinator", "body": "Edit src/cli.py\n" + "x" * 40000},
        comments, "a" * 40,
    )
    assert "Issue #584" in packet
    assert "src/cli.py" in packet
    assert "one remaining test" in packet
    # A successor must see earlier completed slices, not only the last
    # comment's remaining work, while keeping the brief token-bounded.
    assert "old\nHandover: old" in packet
    assert packet.index("Handover: old") < packet.index("Handover: one remaining test")
    assert len(packet) < 38000


def test_start_rolls_back_lease_if_worktree_creation_fails(monkeypatch, tmp_path):
    repo = tmp_path / "work"
    repo.mkdir()
    monkeypatch.setattr(agent, "ROOT", repo)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: "a" * 40)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "One", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    released = []
    monkeypatch.setattr(agent, "release", lambda n, note: released.append(n))
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=1, stderr="cannot add worktree", stdout=""))
    args = agent.build_parser().parse_args(["start", "584"])
    assert agent.cmd_start(args) == 4
    assert released == [584]


@pytest.mark.parametrize("fresh", [False, True])
def test_start_defers_remote_pr_before_creating_duplicate_worktree(monkeypatch, tmp_path, fresh):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Remote pending", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "related_work", lambda *args: [])
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {584: [(90, "sc/issue-584-other")]})
    released = []
    monkeypatch.setattr(agent, "release", lambda n, note: released.append((n, note)))
    args = agent.build_parser().parse_args(["start", "584"] + (["--fresh"] if fresh else []))
    assert agent.cmd_start(args) == 3 and args.retry_selection
    assert released[0][0] == 584 and "#90" in released[0][1]
    assert not list((tmp_path / "worktrees").glob("smoothcast-issue-584-*"))


def test_start_creates_distinct_agent_ids_and_scoped_briefs(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Ticket for both", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    cmd = agent.build_parser().parse_args(["start", "584"])
    assert agent.cmd_start(cmd) == 0
    assert agent.cmd_start(cmd) == 0
    folders = sorted((tmp_path / "worktrees").glob("smoothcast-issue-584-*"))
    assert len(folders) == 2
    ids = []
    for worktree in folders:
        admin = Path(run(worktree, "rev-parse", "--absolute-git-dir"))
        ids.append((admin / "sc-agent-id").read_text().strip())
        packet = (admin / "sc-agent-brief.md").read_text()
        assert "Ticket for both" in packet
        assert "Topic route" in packet
        assert "src/cli.py" in packet
        assert ".kilo/skills/ponytail/SKILL.md" in packet
        assert ".kilo/skills/caveman/SKILL.md" in packet
    assert ids[0] != ids[1]


def test_start_keeps_worktrees_in_the_pool_not_beside_the_repo(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Pooled", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 0
    assert list((tmp_path / "worktrees").glob("smoothcast-issue-584-*"))
    # The project directory must not fill up with one sibling per ticket.
    assert not list(tmp_path.glob("smoothcast-issue-584-*"))


def _ticket_worktree_with_unpushed_work(first: Path, pool: Path, name: str) -> Path:
    target = pool / f"smoothcast-issue-584-{name}"
    run(first, "worktree", "add", "-b", f"sc/issue-584-{name}", str(target), "origin/develop")
    # Unique content per worktree: an earlier step may already have pushed the
    # same carry.txt to develop, which would leave this worktree with nothing to
    # commit and make the helper fail.
    (target / "carry.txt").write_text(f"unpushed {name}\n", encoding="utf-8")
    run(target, "add", "carry.txt")
    run(target, "commit", "-qm", "test: carry (Refs #584)")
    return target


def _coordinator_patch_tail(remote: Path, first: Path, worker: Path, branch: str,
                           merge_subject: str) -> tuple[str, str]:
    """Advance a queued source with a coordinator merge and generated PATCH."""
    source = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{branch}")
    coordinator = remote.parent / "serial-coordinator"
    subprocess.run(["git", "clone", "-q", "-b", "develop", str(remote), str(coordinator)], check=True)
    run(coordinator, "config", "user.email", "coordinator@example.invalid")
    run(coordinator, "config", "user.name", "SmoothCast Coordinator")
    run(coordinator, "fetch", "-q", "origin", branch)
    run(coordinator, "merge", "--no-ff", "-m", merge_subject, f"origin/{branch}")
    version = coordinator / "src/version.py"
    version.write_text(version.read_text(encoding="utf-8").replace(
        "PATCH = 51", "PATCH = 52"), encoding="utf-8")
    run(coordinator, "add", "src/version.py")
    run(coordinator, "commit", "-qm", f"chore(version): advance shipment PATCH {agent.ship_patch.MARKER}")
    head = run(coordinator, "rev-parse", "HEAD")
    run(coordinator, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    run(first, "fetch", "-q", "origin", branch)
    run(worker, "fetch", "-q", "origin", branch)
    run(worker, "merge", "--ff-only", "FETCH_HEAD")
    return source, head


def _write_queued_receipt(worker: Path, branch: str, source: str) -> None:
    admin = Path(run(worker, "rev-parse", "--absolute-git-dir"))
    marker = admin / "sc-agent-task.json"
    marker.write_text(json.dumps({
        "issue": 584, "branch": branch, "files": ["carry.txt"],
        "pending_pr": {"queued": True, "sha": source, "pr": 90,
                       "files": ["carry.txt"], "verification": "compile, ruff"},
    }), encoding="utf-8")


def test_start_resumes_a_queued_receipt_on_exact_coordinator_patch_tail(monkeypatch, tmp_path):
    remote, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    pool = tmp_path / "worktrees"
    pool.mkdir()
    worker = _ticket_worktree_with_unpushed_work(first, pool, "coordinator")
    branch = run(worker, "branch", "--show-current")
    source, head = _coordinator_patch_tail(remote, first, worker, branch, agent.INTEGRATION_MERGE)
    _write_queued_receipt(worker, branch, source)

    assert agent.coordinator_tail(source, head)
    assert agent.resumable_worktree(584, "origin/develop") == (worker, branch)


def test_start_refuses_generated_patch_tail_without_coordinator_merge_proof(monkeypatch, tmp_path):
    remote, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    pool = tmp_path / "worktrees"
    pool.mkdir()
    worker = _ticket_worktree_with_unpushed_work(first, pool, "forged-tail")
    branch = run(worker, "branch", "--show-current")
    source, head = _coordinator_patch_tail(remote, first, worker, branch, "Manual develop merge")
    _write_queued_receipt(worker, branch, source)

    assert agent.ship_patch.is_generated_head(worker)
    assert not agent.coordinator_tail(source, head)
    with pytest.raises(agent.td.DigestError, match="pending delivery journal needs manual review"):
        agent.resumable_worktree(584, "origin/develop")


def test_start_resumes_an_existing_unmerged_worktree(monkeypatch, tmp_path):
    """A restarted/expired ticket reuses its unpushed worktree, not a new branch."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Resume me", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    existing = _ticket_worktree_with_unpushed_work(first, pool, "resume1")
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 0
    assert sorted(p.name for p in pool.glob("smoothcast-issue-584-*")) == ["smoothcast-issue-584-resume1"]
    assert (existing / "carry.txt").exists()  # unpushed work is preserved, not forked


def test_start_can_resume_the_unique_matching_local_pr(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Local pending", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "related_work", lambda *args: [])
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    existing = _ticket_worktree_with_unpushed_work(first, pool, "resume1")
    branch = run(existing, "branch", "--show-current")
    monkeypatch.setattr(agent, "open_ticket_prs", lambda: {584: [(90, branch)]})
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 0
    assert list(pool.glob("smoothcast-issue-584-*")) == [existing]


def test_start_fresh_flag_forks_a_new_worktree(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Fork", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    _ticket_worktree_with_unpushed_work(first, pool, "resume1")
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584", "--fresh"])) == 0
    assert len(list(pool.glob("smoothcast-issue-584-*"))) == 2


def test_start_does_not_resume_a_dirty_worktree(monkeypatch, tmp_path):
    """Uncommitted work must never be silently adopted by a new start."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Dirty", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    dirty = _ticket_worktree_with_unpushed_work(first, pool, "dirty1")
    (dirty / "scratch.txt").write_text("uncommitted\n", encoding="utf-8")
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 0
    assert len(list(pool.glob("smoothcast-issue-584-*"))) == 2
    assert (dirty / "scratch.txt").exists()


def test_prune_removes_merged_clean_worktrees_and_preserves_dirty_ones(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    monkeypatch.setattr(agent, "recent_comments", lambda *a, **k: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    merged = pool / "smoothcast-issue-1-aaaa1111"
    dirty = pool / "smoothcast-issue-2-bbbb2222"
    run(first, "worktree", "add", "--detach", str(merged), "origin/develop")
    run(first, "worktree", "add", "--detach", str(dirty), "origin/develop")
    (dirty / "wip.txt").write_text("unshipped work\n", encoding="utf-8")
    assert agent.cmd_prune(agent.build_parser().parse_args(["prune"])) == 0
    assert not merged.exists()
    assert dirty.exists() and (dirty / "wip.txt").exists()


def test_prune_never_touches_kilo_or_manual_worktrees(monkeypatch, tmp_path):
    """Only agent.py's own smoothcast-issue-<n>-* worktrees may ever be removed."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    monkeypatch.setattr(agent, "recent_comments", lambda *a, **k: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    kilo = pool / "chartreuse-impala"  # Kilo Agent Manager worktree, no issue number
    manual = pool / "smoothcast-reconcile"
    ours = pool / "smoothcast-issue-3-cccc3333"
    for target in (kilo, manual, ours):
        run(first, "worktree", "add", "--detach", str(target), "origin/develop")
    assert agent.cmd_prune(agent.build_parser().parse_args(["prune"])) == 0
    assert kilo.exists() and manual.exists()
    assert not ours.exists()


def test_prune_dry_run_reports_without_removing(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    monkeypatch.setattr(agent, "recent_comments", lambda *a, **k: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    merged = pool / "smoothcast-issue-4-dddd4444"
    run(first, "worktree", "add", "--detach", str(merged), "origin/develop")
    assert agent.cmd_prune(agent.build_parser().parse_args(["prune", "--dry-run"])) == 0
    assert merged.exists()  # a dry run removes nothing
    run(first, "branch", "sc/issue-5-eeee5555", "origin/develop")
    assert agent.cmd_prune(agent.build_parser().parse_args(["prune", "--dry-run"])) == 0
    assert "sc/issue-5-eeee5555" in run(first, "branch", "--format=%(refname:short)").split()


def test_prune_drops_merged_issue_branches_but_keeps_active_and_unmerged(monkeypatch, tmp_path):
    """Hygiene guard: landed ticket branches go; live, unmerged and other refs stay."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    remote = run(first, "rev-parse", "origin/develop")
    run(first, "branch", "sc/issue-900-merged", "origin/develop")
    run(first, "branch", "keep/not-a-ticket", "origin/develop")
    pool = tmp_path / "worktrees"
    pool.mkdir()
    run(first, "worktree", "add", "-b", "sc/issue-901-active",
        str(pool / "smoothcast-issue-901-active"), "origin/develop")
    run(first, "checkout", "-qb", "sc/issue-902-unmerged", "origin/develop")
    commit(first, "unmerged.txt", "unmerged ticket work\n")
    run(first, "checkout", "-q", "develop")
    assert agent.prune_merged_issue_branches(remote) == ["sc/issue-900-merged"]
    left = run(first, "branch", "--format=%(refname:short)").split()
    assert "sc/issue-900-merged" not in left
    assert "sc/issue-901-active" in left and "sc/issue-902-unmerged" in left
    assert "keep/not-a-ticket" in left


def test_prune_drops_patch_equivalent_duplicate_branch(monkeypatch, tmp_path):
    """A branch whose identical change landed under another SHA is redundant.

    This is the "lingering work" case: the tip is not an ancestor of develop, so
    the old ancestor-only rule could never reclaim it.
    """
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    run(first, "checkout", "-qb", "sc/issue-903-dup", "origin/develop")
    (first / "dup.txt").write_text("same change\n", encoding="utf-8")
    run(first, "add", "dup.txt")
    run(first, "commit", "-qm", "duplicate (Refs #903)")
    run(first, "checkout", "-q", "develop")
    (first / "dup.txt").write_text("same change\n", encoding="utf-8")
    run(first, "add", "dup.txt")
    run(first, "commit", "-qm", "real change (Refs #903)")  # different SHA, same patch
    run(first, "push", "-q", "origin", "develop")
    remote = run(first, "rev-parse", "origin/develop")
    assert agent.prune_merged_issue_branches(remote) == ["sc/issue-903-dup"]
    assert "sc/issue-903-dup" not in run(first, "branch", "--format=%(refname:short)").split()


def test_prune_keeps_branch_with_unique_patches(monkeypatch, tmp_path):
    """Work that has not landed must never be dropped."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    run(first, "checkout", "-qb", "sc/issue-904-unique", "origin/develop")
    (first / "unique.txt").write_text("only here\n", encoding="utf-8")
    run(first, "add", "unique.txt")
    run(first, "commit", "-qm", "unique (Refs #904)")
    run(first, "checkout", "-q", "develop")
    remote = run(first, "rev-parse", "origin/develop")
    assert agent.prune_merged_issue_branches(remote) == []
    assert "sc/issue-904-unique" in run(first, "branch", "--format=%(refname:short)").split()


def test_split_pytest_drops_xdist_and_keeps_named_flags():
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "auto",
           "tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py"]
    base, files = agent._split_pytest(cmd)
    assert files == ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py"]
    assert "-n" not in base and "auto" not in base
    assert base == [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]


def test_small_pytest_step_keeps_one_invocation(monkeypatch):
    assert agent._split_pytest([sys.executable, "-m", "pytest", "tests/test_a.py"]) is None
    calls = []

    def once(cmd, timeout):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""), ""

    monkeypatch.setattr(agent, "_run_once", once)
    cmd = [sys.executable, "-m", "pytest", "-q", "tests/test_a.py", "tests/test_b.py"]
    res, reason = agent.run_headless_check(cmd)
    assert res is not None and res.returncode == 0 and reason == ""
    assert calls == [cmd]


def test_multi_file_pytest_step_runs_one_process_per_file(monkeypatch):
    """A whole-suite step fans out, so one slow file cannot void the rest."""
    seen = []

    def once(cmd, timeout):
        seen.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""), ""

    monkeypatch.setattr(agent, "_run_once", once)
    files = [f"tests/test_{letter}.py" for letter in "abcd"]
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *files]
    res, reason = agent.run_headless_check(cmd)
    assert res is not None and res.returncode == 0 and reason == ""
    assert sorted(seen) == files  # each file exactly once, in its own process


def test_pytest_batching_reports_a_failure_as_decisive(monkeypatch):
    def once(cmd, timeout):
        bad = cmd[-1].endswith("test_b.py")
        return subprocess.CompletedProcess(
            cmd, 1 if bad else 0,
            stdout="FAILED tests/test_b.py::test_x\n" if bad else "", stderr=""), ""

    monkeypatch.setattr(agent, "_run_once", once)
    files = [f"tests/test_{letter}.py" for letter in "abcd"]
    cmd = [sys.executable, "-m", "pytest", "-q", *files]
    res, reason = agent.run_headless_check(cmd)
    assert res is not None and res.returncode == 1 and reason == ""
    assert "tests/test_b.py::test_x" in res.stdout


def test_pytest_batching_stall_is_unverified_not_a_pass(monkeypatch):
    """A batch that hits the budget must never be counted as passing."""
    def once(cmd, timeout):
        if cmd[-1].endswith("test_c.py"):
            return None, "pytest exceeded 180s time budget"
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""), ""

    monkeypatch.setattr(agent, "_run_once", once)
    files = [f"tests/test_{letter}.py" for letter in "abcd"]
    cmd = [sys.executable, "-m", "pytest", "-q", *files]
    res, reason = agent.run_headless_check(cmd)
    assert res is None
    assert "1 of 4 test files unresolved" in reason


def _open_gate_when_phase_budget_is_spent(monkeypatch, gate):
    original = agent._finish_ring1

    def finish(*args):
        gate.set()
        return original(*args)

    monkeypatch.setattr(agent, "_finish_ring1", finish)


@pytest.mark.parametrize("own", [False, True], ids=["static-guard", "author-test"])
def test_ring1_files_outlast_the_phase_budget_while_permits_are_free(monkeypatch, own):
    """#7691: the phase clock alone never leaves a Ring1 file UNVERIFIED."""
    spent = threading.Event()
    ran = []

    def held(cmd, timeout):
        spent.wait(10)      # no file can resolve until both phase windows have expired
        ran.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""), ""

    _open_gate_when_phase_budget_is_spent(monkeypatch, spent)
    monkeypatch.setattr(agent, "_run_once", held)
    monkeypatch.setattr(agent, "pytest_workers", lambda files: 1)
    monkeypatch.setattr(agent, "PRIORITY_FILES", 1)
    files = [f"tests/test_{letter}.py" for letter in "abcdefgh"]
    if own:
        monkeypatch.setattr(agent, "_ship_own_tests", set(files))
    else:
        monkeypatch.setattr(agent, "STATIC_GUARDS", tuple(files))
    res, reason = agent.run_headless_check([sys.executable, "-m", "pytest", "-q", *files], timeout=1)
    assert res is not None and res.returncode == 0 and reason == ""
    assert ran == files


def test_ring1_wait_ends_when_the_permit_is_refused(monkeypatch):
    spent, hold = threading.Event(), threading.Event()
    files = [f"tests/test_{letter}.py" for letter in "abcdefgh"]

    def busy(cmd, timeout):
        if cmd[-1] == files[0]:
            spent.wait(10)
            return None, "pytest shared process budget unavailable: none free"
        hold.wait(10)       # would pass if the wait went on after the refusal
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""), ""

    _open_gate_when_phase_budget_is_spent(monkeypatch, spent)
    monkeypatch.setattr(agent, "_run_once", busy)
    monkeypatch.setattr(agent, "pytest_workers", lambda files: 1)
    monkeypatch.setattr(agent, "PRIORITY_FILES", 1)
    monkeypatch.setattr(agent, "STATIC_GUARDS", tuple(files))
    try:
        res, reason = agent.run_headless_check([sys.executable, "-m", "pytest", "-q", *files], timeout=1)
    finally:
        hold.set()
    assert res is None and "8 of 8 test files unresolved" in reason


def test_pytest_phase_is_bounded_and_reports_stragglers(monkeypatch):
    """The whole phase obeys one deadline; unreached files are unresolved, not lost."""
    def slow(cmd, timeout):
        time.sleep(5)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""), ""

    monkeypatch.setattr(agent, "_run_once", slow)
    files = [f"tests/test_{letter}.py" for letter in "abcd"]
    cmd = [sys.executable, "-m", "pytest", "-q", *files]
    started = time.monotonic()
    res, reason = agent.run_headless_check(cmd, timeout=1)
    assert time.monotonic() - started < 4  # did not wait for the slow files
    assert res is None
    assert "4 of 4 test files unresolved" in reason
    assert "4 of the 4 most relevant files" in reason  # nothing near the change drops silently


def test_prune_helper_bounds_the_sweep_to_one_issue(monkeypatch, tmp_path):
    """A finish reclaims only its own issue's merged worktrees, nothing else."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    pool = tmp_path / "worktrees"
    pool.mkdir()
    merged_seven = pool / "smoothcast-issue-7-aaaa1111"
    dirty_seven = pool / "smoothcast-issue-7-bbbb2222"
    merged_eight = pool / "smoothcast-issue-8-cccc3333"
    for target in (merged_seven, dirty_seven, merged_eight):
        run(first, "worktree", "add", "--detach", str(target), "origin/develop")
    (dirty_seven / "wip.txt").write_text("unshipped work\n", encoding="utf-8")
    remote = run(first, "rev-parse", "origin/develop")
    removed, kept = agent.prune_merged_worktrees(
        remote, here=Path.cwd().resolve(), live=set(), only_issue=7)
    assert len(removed) == 1
    assert not merged_seven.exists()
    # Unrelated issues and dirty work for the same issue are always preserved.
    assert merged_eight.exists()
    assert dirty_seven.exists() and (dirty_seven / "wip.txt").exists()
    assert kept >= 2


def test_prune_helper_preserves_unmerged_worktrees_of_the_same_issue(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    pool = tmp_path / "worktrees"
    pool.mkdir()
    unmerged = pool / "smoothcast-issue-9-dddd4444"
    run(first, "worktree", "add", "-b", "sc/issue-9-dddd4444", str(unmerged), "origin/develop")
    (unmerged / "work.txt").write_text("real work\n", encoding="utf-8")
    run(unmerged, "add", "work.txt")
    run(unmerged, "commit", "-qm", "test: work (Refs #9)")
    remote = run(first, "rev-parse", "origin/develop")
    removed, _ = agent.prune_merged_worktrees(
        remote, here=Path.cwd().resolve(), live=set(), only_issue=9)
    assert removed == []
    assert unmerged.exists()


def test_reclaim_is_best_effort_and_never_raises(monkeypatch, tmp_path):
    """An offline reclamation must never change a recorded finish outcome."""
    def boom(*args, **kwargs):
        raise SystemExit("offline")
    monkeypatch.setattr(agent, "git", boom)
    monkeypatch.setattr(agent, "recent_comments", lambda *a, **k: [])
    assert agent.reclaim_issue_worktrees(584) is None


def test_claim_freshness_rejects_rival_and_reclaims_expired(monkeypatch):
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(agent, "utcnow", lambda: now)
    monkeypatch.setattr(agent, "agent_id", lambda: "ours")
    def event(who, minutes_ago):
        when = now - timedelta(minutes=minutes_ago)
        return {"id": 19, "created_at": when.isoformat(),
                "body": agent.claim_marker(who, ["src/a.py"], 90, when.timestamp())}
    monkeypatch.setattr(agent, "gh", lambda *args: [event("rival", 5)])
    task = {"issue": 584, "files": ["src/a.py"]}
    assert agent.ensure_live_task_claim(task) is False
    reclaimed = []
    monkeypatch.setattr(agent, "gh", lambda *args: [event("rival", 120)])
    monkeypatch.setattr(agent, "cmd_claim", lambda args: reclaimed.append(args.number) or 0)
    assert agent.ensure_live_task_claim(task) is True
    assert reclaimed == [584]


def test_queue_pr_is_created_with_label_and_needs_no_edit(monkeypatch, tmp_path):
    remote, first, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *a, **kw: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    state = queue_pr(monkeypatch, remote, task)
    commit(worker, "native_result.txt", "finished\n")
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    agent.cmd_ship(args)
    assert state["creates"] == 1
    assert state.get("label_on_create") is True
    assert state.get("edits", 0) == 0


def test_legacy_assign_patch_flag_does_not_allocate(monkeypatch, tmp_path):
    remote, first, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *a, **kw: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *a: pytest.fail("not integrated"))
    state = queue_pr(monkeypatch, remote, task)
    commit(first, "connector_result.txt", "delivered\n")
    run(first, "push", "-q", "origin", "develop")
    tip = run(remote, "rev-parse", "develop")
    commit(worker, "native_result.txt", "finished\n")
    source = run(worker, "rev-parse", "HEAD")
    args = agent.build_parser().parse_args(["ship", "--assign-patch", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    assert agent.cmd_ship(args) == 7
    assert state["creates"] == state["labels"] == 1
    assert task["pending_pr"]["sha"] == source
    assert run(remote, "rev-parse", "develop") == tip
    assert run(worker, "rev-parse", "HEAD") == source
    assert "PATCH = 51" in run(worker, "show", "HEAD:src/version.py")
    assert run(worker, "show", "HEAD:native_result.txt") == "finished"
    assert not run(worker, "log", "--format=%s", "--grep=sc-auto-patch", "HEAD")


def test_failed_gate_discards_generated_commits_so_a_fix_can_ship_next(monkeypatch, tmp_path):
    """#700: a blocked push must not strand its generated PATCH/changelog commits.

    Left in place, the agent's follow-up fix landed on top of them and the changelog
    guard refused the whole shipment as a hand-edit.
    """
    remote, _first, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    state = queue_pr(monkeypatch, remote, task)
    develop = run(remote, "rev-parse", "develop")
    outcome = {"code": 1}

    def check(cmd, timeout=180):
        done = subprocess.CompletedProcess(
            cmd, outcome["code"], stdout="FAILED tests/test_x.py::test_mine\n" if outcome["code"] else "",
            stderr="")
        return done, ""

    def plan(changed, tests, extra=(), skip=()):
        assert not skip
        return [("pytest (1 files)", ["pytest"])]

    monkeypatch.setattr(agent, "plan_checks", plan)
    monkeypatch.setattr(agent, "run_headless_check", check)
    monkeypatch.setattr(agent, "attribute_failures", lambda ids, out: {  # the failure is ours
        i: {"verdict": "new", "reason": "passes at base"} for i in ids})
    args = agent.build_parser().parse_args(["ship", "--next", "none"])

    commit(worker, "feature.txt", "needs a fix\n")
    assert agent.cmd_ship(args) == 1
    assert state["creates"] == 0 and "pending_pr" not in task
    assert run(remote, "rev-parse", "develop") == develop
    stranded = run(worker, "log", "--format=%s", "origin/develop..HEAD")
    assert "[sc-auto-patch]" not in stranded and "[sc-auto-changelog]" not in stranded
    assert run(worker, "status", "--porcelain") == ""

    commit(worker, "fix.txt", "now green\n")
    outcome["code"] = 0
    assert agent.cmd_ship(args) == 7
    assert state["creates"] == state["labels"] == 1
    source = run(worker, "rev-parse", "HEAD")
    assert task["pending_pr"]["sha"] == source
    assert run(remote, "rev-parse", "develop") == develop
    assert run(remote, "rev-parse", f"refs/heads/{task['branch']}") == source
    assert run(worker, "show", "HEAD:feature.txt") == "needs a fix"
    assert run(worker, "show", "HEAD:fix.txt") == "now green"


def test_private_auto_commit_only_tracks_known_files(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    run(work, "init", "-q")
    run(work, "config", "user.email", "test@example.invalid")
    run(work, "config", "user.name", "SmoothCast Test")
    (work / "existing.py").write_text("a = 1\n")
    run(work, "add", ".")
    run(work, "commit", "-qm", "baseline")
    (work / "existing.py").write_text("a = 2\n")
    (work / "untracked.py").write_text("not_auto_staged = True\n")
    monkeypatch.setattr(agent, "ROOT", work)
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 584})
    a = argparse.Namespace(message="fix: small change", dry_run=False, files="")
    assert agent.commit_private_slice(a) == 0
    assert "Refs #584" in run(work, "log", "-1", "--format=%s")
    assert "existing.py" in run(work, "show", "--format=", "--name-only", "HEAD")
    assert "untracked.py" not in run(work, "show", "--format=", "--name-only", "HEAD")
    a.files = "untracked.py"
    a.message = "test: add source"
    assert agent.commit_private_slice(a) == 0
    assert "untracked.py" in run(work, "show", "--format=", "--name-only", "HEAD")
    a.files = "../danger.py"
    assert agent.commit_private_slice(a) == 2
    for unsafe in (":(glob)**/*.py", "*.py", "existing.py?", "."):
        a.files = unsafe
        assert agent.commit_private_slice(a) == 2
    (work / "entire_directory").mkdir()
    (work / "entire_directory" / "untracked.py").write_text("x = 3\n")
    a.files = "entire_directory"
    assert agent.commit_private_slice(a) == 2
    assert not (work / "entire_directory" / "untracked.py").is_symlink()
    assert "entire_directory/untracked.py" not in run(
        work, "show", "--format=", "--name-only", "HEAD")


def test_dry_run_cannot_create_auto_commit(monkeypatch):
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 584})
    a = argparse.Namespace(message="fix: code", dry_run=True, files="")
    assert agent.commit_private_slice(a) == 2


def test_ship_records_true_multiline_handover_only_once(monkeypatch):
    seen = []
    comments = []
    def gh(*args):
        if args[0].endswith("/comments?per_page=100"):
            return list(comments)
        if args[:2] == ("-X", "POST"):
            body = args[-1][5:]
            comments.append({"body": body})
            seen.append(body)
            return {"id": 12}
        raise AssertionError(args)
    monkeypatch.setattr(agent, "gh", gh)
    sha = "a" * 40
    assert agent.publish_ship_handover({"issue": 584}, sha, ["src/a.py"],
                                       "compile passed", "more tests") is True
    assert agent.publish_ship_handover({"issue": 584}, sha, ["src/a.py"],
                                       "compile passed", "more tests") is True
    assert len(seen) == 1
    assert "\nHandover: more tests\nCommit: " in seen[0]
    assert f"<!-- sc-ship v1 sha={sha} -->" in seen[0]


def test_failed_post_recovers_durable_handover_after_remote_push(monkeypatch, tmp_path):
    """A finished code push must remain attributable after GitHub comment failure."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    sha = run(first, "rev-parse", "HEAD")
    task = {"issue": 584, "files": ["src/a.py"],
            "pending_handover": {"sha": sha, "files": ["src/a.py"],
                                 "verification": "tests: 4 passed",
                                 "next": "review startup"}}
    assert agent.persist_private_task(task)
    admin = Path(run(first, "rev-parse", "--absolute-git-dir"))
    assert (admin / "sc-agent-task.json").exists()
    calls = []
    def flaky_post(*args):
        calls.append(args)
        return len(calls) > 1
    monkeypatch.setattr(agent, "publish_ship_handover", flaky_post)
    assert not agent.recover_pending_handover(task)
    assert "pending_handover" in task
    assert agent.recover_pending_handover(task)
    assert "pending_handover" not in task
    assert "pending_handover" not in (admin / "sc-agent-task.json").read_text()
    assert len(calls) == 2
    assert calls[0][1] == sha and calls[1][1] == sha


def test_recovered_receipt_clears_when_sha_comment_already_exists(monkeypatch, tmp_path):
    """An existing GitHub delivery record is success, not a retry deadlock."""
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    sha = run(first, "rev-parse", "HEAD")
    task = {"issue": 584, "pending_handover": {
        "sha": sha, "files": ["src/a.py"],
        "verification": "pytest: 5 passed", "next": "remaining"}}
    assert agent.persist_private_task(task)
    marker = f"<!-- sc-ship v1 sha={sha} -->"
    def fake_gh(*args):
        if len(args) == 1 and args[0].endswith("/issues/584/comments?per_page=100"):
            return [{"id": 91, "body": f"Progress: already recorded {marker}"}]
        raise AssertionError("existing SHA evidence must never be posted twice")
    monkeypatch.setattr(agent, "gh", fake_gh)
    assert agent.recover_pending_handover(task) is True
    assert "pending_handover" not in task
    folder = Path(run(first, "rev-parse", "--absolute-git-dir"))
    assert "pending_handover" not in (folder / "sc-agent-task.json").read_text()


def test_unpublished_receipt_is_not_reported_as_shipped(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    commit(first, "unpublished.txt", "not delivered\n")
    task = {"issue": 584, "pending_handover": {
        "sha": run(first, "rev-parse", "HEAD"), "files": ["unpublished.txt"],
        "verification": "none", "next": "push"}}
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *a: (_ for _ in ()).throw(
        AssertionError("must never report an unpublished SHA")))
    assert agent.recover_pending_handover(task) is False
    assert "pending_handover" in task


def test_push_success_handover_failure_is_partial_success_not_zero(monkeypatch, tmp_path):
    """The Git SHA is durable even if its issue comment has not landed."""
    remote, _a, worker = seed_git(tmp_path)
    commit(worker, "worker.txt", "delivered code\n")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: False)
    integrate = github_pr(monkeypatch, worker, remote)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    source = run(worker, "rev-parse", "HEAD")
    base = run(remote, "rev-parse", "develop")
    assert agent.cmd_ship(args) == 7
    assert run(remote, "rev-parse", "develop") == base
    assert task["pending_pr"]["sha"] == source
    merge = integrate()
    assert agent.cmd_ship(args) == 7
    assert run(worker, "rev-parse", "HEAD") == run(worker, "rev-parse", "origin/develop") == merge
    assert task["pending_pr"]["sha"] == source
    assert task["pending_pr"]["merge_sha"] == merge
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    assert agent.cmd_ship(args) == 0
    assert "pending_pr" not in task


@pytest.mark.parametrize("later_ticket_work", [False, True])
def test_start_ship_finish_complete_headless_cycle(monkeypatch, tmp_path, later_ticket_work):
    """One real worktree/remote cycle, with only GitHub REST stubbed offline."""
    remote, first, _worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Add a source module", "body": "Edit src/new_feature.py", "state": "open"})
    comments = []
    def fake_gh(*args):
        if args == ("user",):
            return {"login": "ci-agent"}
        if len(args) == 1 and args[0].endswith("/issues/584"):
            return {"state": "open"}
        if len(args) == 1 and "/issues/584/comments?per_page=100" in args[0]:
            return list(comments)
        if args[:2] == ("-X", "POST") and args[2].endswith("/comments"):
            cid = len(comments) + 1
            comments.append({
                "id": cid, "issue": 584,
                "created_at": agent.utcnow().isoformat(),
                "body": args[-1].removeprefix("body="),
            })
            return {"id": cid}
        if args[:2] == ("-X", "POST") and args[2].endswith(("/labels", "/assignees")):
            return {}
        raise AssertionError(f"unexpected GitHub operation: {args!r}")

    monkeypatch.setattr(agent, "gh", fake_gh)
    monkeypatch.setattr(agent, "recent_comments", lambda *args, **kwargs: list(comments))
    real_subprocess = subprocess.run
    def no_network(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_subprocess(cmd, *args, **kwargs)
    monkeypatch.setattr(subprocess, "run", no_network)

    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 0
    trees = list((tmp_path / "worktrees").glob("smoothcast-issue-584-*"))
    assert len(trees) == 1
    worktree = trees[0]
    monkeypatch.setattr(agent, "ROOT", worktree)
    integrate = github_pr(monkeypatch, worktree, remote, merge_message="Merge ticket PR (Refs #584)")
    (worktree / "src/new_feature.py").write_text("VALUE = 42\n", encoding="utf-8")
    ship = agent.build_parser().parse_args([
        "ship", "--message", "feat: add source", "--files", "src/new_feature.py",
        "--next", "Review acceptance", "--skip-checks"])
    base = run(remote, "rev-parse", "develop")
    assert agent.cmd_ship(ship) == 7
    source = run(worktree, "rev-parse", "HEAD")
    assert run(remote, "rev-parse", "develop") == base
    assert agent.private_task()["pending_pr"]["sha"] == source
    assert not any("sc-ship v1 sha=" in c["body"] for c in comments)
    commit_sha = integrate()
    assert agent.cmd_ship(ship) == 0
    assert commit_sha == run(worktree, "rev-parse", "HEAD") == run(remote, "rev-parse", "develop")
    assert subprocess.run(["git", "merge-base", "--is-ancestor", source, commit_sha],
                          cwd=worktree, capture_output=True).returncode == 0
    if later_ticket_work:
        run(first, "pull", "--ff-only", "-q", "origin", "develop")
        commit(first, "successor.txt", "newer ticket work")
        run(first, "push", "-q", "origin", "develop")
    subjects = run(worktree, "log", "--format=%s", "-6").splitlines()
    assert any("Refs #584" in subject for subject in subjects)
    assert any("sc-ship v1 sha=" in c["body"] for c in comments)
    assert any("Commit: " + commit_sha in c["body"] for c in comments)

    finish = agent.build_parser().parse_args([
        "finish", "--done", "Source slice delivered", "--next", "More testing",
        "--verification", "not run (unverified)"])
    if later_ticket_work:
        assert agent.cmd_finish(finish) == 3
        # Refusal must never emit a successful finish receipt for unreviewed successor work.
        assert not any("sc-finish v1" in c["body"] for c in comments)
        return
    assert agent.cmd_finish(finish) == 0
    bodies = "\n".join(c["body"] for c in comments)
    assert "Handover: More testing" in bodies
    assert "<!-- sc-release v1" in bodies
    assert not agent.active_claims(agent.parse_events(comments), agent.utcnow())
    assert run(worktree, "show", "origin/develop:src/new_feature.py") == "VALUE = 42"
    # An agent cycle must never create or promote main.
    assert subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", "refs/heads/main"],
        cwd=worktree).returncode != 0


def test_two_independent_agents_rebase_without_losing_a_commit(monkeypatch, tmp_path):
    remote, a, b = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", b)
    task = ticket(b)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    integrate = github_pr(monkeypatch, b, remote)
    commit(b, "b.txt", "B\n")
    commit(a, "a.txt", "A\n")
    run(a, "push", "-q", "origin", "HEAD:develop")
    base = run(remote, "rev-parse", "develop")
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    assert run(remote, "rev-parse", "develop") == base
    integrate()
    assert agent.cmd_ship(args) == 0
    run(b, "fetch", "-q", "origin", "develop")
    assert (b / "a.txt").read_text() == "A\n"
    assert (b / "b.txt").read_text() == "B\n"
    history = run(b, "log", "origin/develop", "--format=%s")
    assert "a.txt" in history and "b.txt" in history


def test_lost_push_ack_is_not_a_failed_or_duplicated_commit(monkeypatch, tmp_path):
    remote, _a, b = seed_git(tmp_path)
    commit(b, "b.txt", "B\n")
    monkeypatch.setattr(agent, "ROOT", b)
    task = ticket(b)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    state = queue_pr(monkeypatch, remote, task)
    develop = run(remote, "rev-parse", "develop")
    source = run(b, "rev-parse", "HEAD")
    real_run = subprocess.run
    pushes = []
    def lost_ack(command, **kwargs):
        if command[:2] == ["git", "push"]:
            ok = real_run(command, **kwargs)
            assert ok.returncode == 0
            pushes.append(1)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="connection lost")
        return real_run(command, **kwargs)
    monkeypatch.setattr(agent.subprocess, "run", lost_ack)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    assert task["pending_pr"]["sha"] == source
    assert state["creates"] == 0
    assert agent.cmd_ship(args) == 7
    assert len(pushes) == 1
    assert state["creates"] == state["labels"] == 1
    assert run(remote, "rev-parse", f"refs/heads/{task['branch']}") == source
    assert run(remote, "rev-parse", "develop") == develop
    assert run(b, "rev-parse", "HEAD") == source


def test_lost_push_ack_and_failed_fetch_replays_exact_remote_sha(monkeypatch, tmp_path, capsys):
    """Two consecutive transport failures must not strand a shipped SHA."""
    remote, _seed, worker = seed_git(tmp_path)
    commit(worker, "delivered.txt", "the code actually landed\n")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    handovers = []
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args:
                        handovers.append(args) or True)
    state = queue_pr(monkeypatch, remote, task)
    develop = run(remote, "rev-parse", "develop")
    real_run = subprocess.run
    pushes = []
    failed_fetch = []

    def lost_ack_and_fetch(command, **kwargs):
        if command[:2] == ["git", "push"]:
            pushes.append(1)
            result = real_run(command, **kwargs)
            assert result.returncode == 0
            return subprocess.CompletedProcess(
                command, 1, stdout="", stderr="push ack lost") if len(pushes) == 1 else result
        if command[:2] == ["git", "fetch"] and pushes and len(failed_fetch) < 2:
            failed_fetch.append(1)
            return subprocess.CompletedProcess(
                command, 128, stdout="", stderr="Could not resolve host: https://user:secret@example.org")
        return real_run(command, **kwargs)

    monkeypatch.setattr(agent.subprocess, "run", lost_ack_and_fetch)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    sha = run(worker, "rev-parse", "HEAD")
    admin = Path(run(worker, "rev-parse", "--absolute-git-dir"))
    assert task["pending_pr"]["sha"] == sha
    journal = admin / "sc-agent-task.json"
    assert json.loads(journal.read_text())["pending_pr"]["sha"] == sha
    assert handovers == []
    for _ in range(2):
        assert agent.cmd_ship(args) == 7
        assert task["pending_pr"]["sha"] == sha
        assert len(pushes) == 1 and state["creates"] == 0
    output = capsys.readouterr()
    assert "Native Git fetch failed (dns)" in output.out
    assert "secret" not in output.out + output.err
    assert agent.cmd_ship(args) == 7
    assert len(pushes) == 1
    assert state["creates"] == state["labels"] == 1
    assert handovers == []
    assert run(remote, "rev-parse", "develop") == develop
    assert run(remote, "rev-parse", f"refs/heads/{task['branch']}") == sha
    assert json.loads(journal.read_text())["pending_pr"]["sha"] == sha


def test_write_ahead_receipt_survives_process_death_during_push(monkeypatch, tmp_path):
    import json
    import pytest

    remote, _seed, worker = seed_git(tmp_path)
    commit(worker, "crash.txt", "delivered despite process death\n")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    handovers = []
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args:
                        handovers.append(args) or True)
    state = queue_pr(monkeypatch, remote, task)
    develop = run(remote, "rev-parse", "develop")
    real_run = subprocess.run
    feature = run(worker, "rev-parse", "HEAD")
    admin = Path(run(worker, "rev-parse", "--absolute-git-dir"))
    journal = admin / "sc-agent-task.json"
    pushes = []
    pushed_tips = []

    def interrupted(command, **kwargs):
        if command[:2] == ["git", "push"]:
            tip = run(worker, "rev-parse", "HEAD")
            if not pushes:
                # The write-ahead receipt names the exact tip before crossing
                # the push boundary, so a process death cannot lose attribution.
                assert json.loads(journal.read_text())["pending_pr"]["sha"] == tip
                assert json.loads(journal.read_text())["pending_pr"]["queued"] is True
            pushes.append(1)
            pushed_tips.append(tip)
            result = real_run(command, **kwargs)
            assert result.returncode == 0
            if len(pushes) == 1:
                raise KeyboardInterrupt
            return result
        return real_run(command, **kwargs)

    monkeypatch.setattr(agent.subprocess, "run", interrupted)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    with pytest.raises(KeyboardInterrupt):
        agent.cmd_ship(args)
    assert handovers == []

    # Reconstruct memory from disk as a fresh agent process would.
    task = json.loads(journal.read_text())
    assert task["pending_pr"]["sha"] == feature and state["creates"] == 0
    state = queue_pr(monkeypatch, remote, task)
    assert agent.cmd_ship(args) == 7
    assert len(pushes) == 1 and pushed_tips == [feature]
    assert state["creates"] == state["labels"] == 1
    assert handovers == []
    assert run(remote, "rev-parse", f"refs/heads/{task['branch']}") == feature
    assert run(remote, "rev-parse", "develop") == develop
    assert json.loads(journal.read_text())["pending_pr"]["sha"] == feature


def test_corrupted_managed_task_marker_never_becomes_unowned_ship(monkeypatch, tmp_path):
    import pytest

    _, first, _ = seed_git(tmp_path)
    target = tmp_path / "private"
    run(first, "worktree", "add", "--detach", str(target), "origin/develop")
    monkeypatch.setattr(agent, "ROOT", target)
    admin = Path(run(target, "rev-parse", "--absolute-git-dir"))
    journal = admin / "sc-agent-task.json"
    for malformed in ("{broken", "[]", '{"issue": false}', '{"issue": 584, "files": "src/a.py"}',
                      '{"issue": 584, "pending_handover": null}',
                      '{"issue": 584, "pending_push": {}, "pending_handover": {}}'):
        journal.write_text(malformed, encoding="utf-8")
        with pytest.raises(agent.td.DigestError, match="private task journal"):
            agent.private_task()
        # No actual push should ever be attempted with corrupt ownership state.
        with pytest.raises(agent.td.DigestError, match="private task journal"):
            agent.cmd_ship(agent.build_parser().parse_args(["ship", "--skip-checks"]))
    journal.write_text('{"issue": 584, "files": ["src/a.py"]}', encoding="utf-8")
    assert agent.private_task() == {"issue": 584, "files": ["src/a.py"]}


def test_malformed_receipt_blocks_recovery_instead_of_being_ignored(monkeypatch):
    monkeypatch.setattr(agent, "persist_private_task", lambda task: (_ for _ in ()).throw(
        AssertionError("invalid delivery evidence must not be discarded")))
    for bad in (None, "", [], 123):
        assert not agent.recover_uncertain_push({"issue": 584, "pending_push": bad})
        assert not agent.recover_pending_handover({"issue": 584, "pending_handover": bad})


def test_ship_does_not_push_when_write_ahead_journal_cannot_be_saved(monkeypatch, tmp_path):
    _remote, _seed, worker = seed_git(tmp_path)
    commit(worker, "unsent.txt", "preserve unpublished work\n")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: False)
    real_run = subprocess.run

    def no_push(command, **kwargs):
        assert command[:2] != ["git", "push"]
        return real_run(command, **kwargs)

    monkeypatch.setattr(agent.subprocess, "run", no_push)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    assert "pending_pr" not in task
    assert run(worker, "rev-parse", "HEAD") != run(worker, "rev-parse", "origin/develop")
    assert (worker / "unsent.txt").read_text() == "preserve unpublished work\n"


def test_failed_push_and_failed_fetch_retries_unpublished_code(monkeypatch, tmp_path):
    """Never publish a handover for an SHA the remote does not contain."""
    remote, _seed, worker = seed_git(tmp_path)
    commit(worker, "retry.txt", "needs a real push\n")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    handovers = []
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args:
                        handovers.append(args) or True)
    state = queue_pr(monkeypatch, remote, task)
    develop = run(remote, "rev-parse", "develop")
    real_run = subprocess.run
    pushes = []
    failed_fetch = []

    def failed_transport(command, **kwargs):
        if command[:2] == ["git", "push"]:
            pushes.append(1)
            if len(pushes) == 1:
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="push offline")
        if command[:2] == ["git", "fetch"] and pushes and not failed_fetch:
            failed_fetch.append(1)
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="fetch offline")
        return real_run(command, **kwargs)

    monkeypatch.setattr(agent.subprocess, "run", failed_transport)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    sha = run(worker, "rev-parse", "HEAD")
    assert task["pending_pr"]["sha"] == sha
    assert state["creates"] == 0 and handovers == []
    assert not run(remote, "for-each-ref", "--format=%(objectname)", f"refs/heads/{task['branch']}")
    assert agent.cmd_ship(args) == 7
    assert len(pushes) == 1 and state["creates"] == 0
    assert agent.cmd_ship(args) == 7
    assert len(pushes) == 2
    assert state["creates"] == state["labels"] == 1
    assert handovers == []
    assert run(remote, "rev-parse", f"refs/heads/{task['branch']}") == sha
    assert run(worker, "rev-parse", "HEAD") == sha
    assert run(remote, "rev-parse", "develop") == develop
    assert run(worker, "show", "HEAD:retry.txt") == "needs a real push"


def test_uncertain_push_refuses_ambiguous_remote_ancestry(monkeypatch):
    task = {"issue": 584, "pending_push": {"sha": "a" * 40}}
    monkeypatch.setattr(agent.subprocess, "run",
                        lambda *args, **kwargs: SimpleNamespace(returncode=128))
    monkeypatch.setattr(agent, "persist_private_task", lambda task: (_ for _ in ()).throw(
        AssertionError("ambiguous ancestry must not alter the receipt")))
    assert agent.recover_uncertain_push(task) is False
    assert "pending_push" in task


def test_competing_push_retries_and_keeps_both_changes(monkeypatch, tmp_path):
    remote, a, b = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", b)
    task = ticket(b)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    integrate = github_pr(monkeypatch, b, remote)
    commit(b, "b.txt", "B\n")
    real_run = subprocess.run
    pushes = []
    def contest(command, **kwargs):
        if command[:2] == ["git", "push"]:
            pushes.append(1)
            if len(pushes) == 1:
                # A competing agent lands on develop between our rebase and push.
                commit(a, "a.txt", "A\n")
                run(a, "push", "-q", "origin", "HEAD:develop")
        return real_run(command, **kwargs)
    monkeypatch.setattr(agent.subprocess, "run", contest)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    assert run(remote, "show", "develop:a.txt") == "A"
    assert len(pushes) == 1
    monkeypatch.setattr(agent.subprocess, "run", real_run)
    integrate()
    assert agent.cmd_ship(args) == 0
    # The coordinator PR merge preserves both the incoming develop change and ours.
    assert run(b, "show", "origin/develop:a.txt") == "A"
    assert run(b, "show", "origin/develop:b.txt") == "B"


def test_invalid_version_jump_is_blocked_even_with_skip_checks(monkeypatch, tmp_path):
    _remote, _a, b = seed_git(tmp_path)
    commit(b, "src/version.py", "MAJOR = 1\nMINOR = 2\nPATCH = 53\n")
    monkeypatch.setattr(agent, "ROOT", b)
    task = ticket(b)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 6
    assert run(b, "rev-parse", "HEAD") != run(b, "rev-parse", "origin/develop")


def test_finish_never_modifies_foreign_issue_from_private_worktree(monkeypatch):
    args = agent.build_parser().parse_args([
        "finish", "585", "--done", "work", "--next", "remaining tests"])
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 584, "branch": "sc/issue-584-test"})
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: "sc/issue-584-test")
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("foreign issue must not be read or modified")))
    assert agent.cmd_finish(args) == 2


def test_finish_requires_private_worktree_even_with_explicit_issue(monkeypatch):
    args = agent.build_parser().parse_args([
        "finish", "584", "--done", "work", "--next", "remaining tests"])
    monkeypatch.setattr(agent, "private_task", lambda: None)
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("non-owned finish must not contact GitHub")))
    assert agent.cmd_finish(args) == 2


def test_finish_refuses_unknown_push_without_releasing_or_closing(monkeypatch):
    task = {"issue": 584, "branch": "sc/issue-584-test", "pending_push": {"sha": "a" * 40}}
    args = agent.build_parser().parse_args([
        "finish", "--done", "implemented", "--next", "more tests"])
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: "sc/issue-584-test" if args[0] == "branch" else "")
    monkeypatch.setattr(agent, "recover_uncertain_push", lambda task: False)
    monkeypatch.setattr(agent, "recover_pending_handover", lambda task: (_ for _ in ()).throw(
        AssertionError("must resolve uncertain push before handover")))
    monkeypatch.setattr(agent, "release", lambda *args: (_ for _ in ()).throw(
        AssertionError("must never release a potentially unpublished SHA")))
    monkeypatch.setattr(agent, "close_issue", lambda *args: (_ for _ in ()).throw(
        AssertionError("must never close a ticket while push is uncertain")))
    assert agent.cmd_finish(args) == 5


def test_finish_does_not_release_when_previous_ship_handover_is_pending(monkeypatch):
    args = agent.build_parser().parse_args([
        "finish", "--done", "work", "--next", "remaining"])
    monkeypatch.setattr(agent, "private_task",
                        lambda: {"issue": 584, "branch": "sc/issue-584-test", "pending_handover": {"sha": "a" * 40}})
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: "sc/issue-584-test" if args[0] == "branch" else "")
    monkeypatch.setattr(agent, "recover_pending_handover", lambda task: False)
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: (_ for _ in ()).throw(
        AssertionError("should not refresh lease before recovering receipt")))
    monkeypatch.setattr(agent, "release", lambda *args: (_ for _ in ()).throw(
        AssertionError("must not release while pending receipt exists")))
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("must not finish ticket while receipt unresolved")))
    assert agent.cmd_finish(args) == 7


def test_finish_fences_stale_claim_even_when_not_closing(monkeypatch):
    args = agent.build_parser().parse_args([
        "finish", "--done", "work", "--next", "remaining"])
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 584, "branch": "sc/issue-584-test"})
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: "sc/issue-584-test" if args[0] == "branch" else "")
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: False)
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("stale agent must not create an authoritative handover")))
    assert agent.cmd_finish(args) == 3


def test_finish_refuses_stale_issue_specific_develop_revision(monkeypatch):
    task = {"issue": 584, "branch": "sc/issue-584-test"}
    args = agent.build_parser().parse_args(
        ["finish", "--done", "all complete", "--next", "none",
         "--verification", "pytest: passing", "--checklist", "all acceptance", "--close"])
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs:
                        "sc/issue-584-test" if args[0] == "branch" else "" if args[0] == "status" else "a" * 40)
    monkeypatch.setattr(agent, "recover_pending_handover", lambda task: True)
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "ticket_commits", lambda number, *_rev: ["b" * 40])
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("must not publish, close or release with stale ticket state")))
    calls = []
    def probe(command, **kwargs):
        if command[:3] == ["git", "merge-base", "--is-ancestor"]:
            calls.append(command[-2:])
            # HEAD is on develop, but newer issue commit is not in our worktree.
            return SimpleNamespace(returncode=0 if len(calls) == 1 else 1)
        raise AssertionError(command)
    monkeypatch.setattr(agent.subprocess, "run", probe)
    assert agent.cmd_finish(args) == 3
    assert calls == [["a" * 40, "a" * 40], ["b" * 40, "a" * 40]]


def test_finish_requires_closed_criteria_and_idempotently_posts(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "ROOT", tmp_path)
    monkeypatch.setattr(agent, "private_task", lambda: {"issue": 584, "branch": "sc/issue-584-test"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: "sc/issue-584-test" if args[0] == "branch" else "" if args[0] == "status" else "a" * 40)
    monkeypatch.setattr(agent, "ticket_commits", lambda n: ["a" * 40])
    monkeypatch.setattr(agent, "owner_checkout", lambda: None)  # #2342: no real git here
    # Hermetic identity: agent_id() otherwise reads the git dir (#3270 handover marker).
    monkeypatch.setenv("SC_AGENT", "agent-test584")
    def fake_subprocess(args, **kwargs):
        if args[:3] == ["git", "merge-base", "--is-ancestor"]:
            return SimpleNamespace(returncode=0)
        raise AssertionError(args)
    monkeypatch.setattr(agent.subprocess, "run", fake_subprocess)
    state = []
    def gh(*args):
        if args[0].endswith("/comments?per_page=100"):
            return [{"body": body} for body in state]
        if args[:2] == ("-X", "POST"):
            state.append(args[-1][5:])
            return {"id": len(state)}
        raise AssertionError(args)
    monkeypatch.setattr(agent, "gh", gh)
    released = []
    closed = []
    monkeypatch.setattr(agent, "release", lambda n, note: released.append(n))
    monkeypatch.setattr(agent, "close_issue", lambda n: closed.append(n))
    incomplete = agent.build_parser().parse_args(
        ["finish", "--done", "implementation", "--next", "still testing", "--close"])
    assert agent.cmd_finish(incomplete) == 2
    partial = agent.build_parser().parse_args(
        ["finish", "--done", "implementation", "--next", "still testing"])
    assert agent.cmd_finish(partial) == 0
    assert len(state) == 1 and "sc-close v1" not in state[0]
    assert "<!-- sc-handover v1 agent=agent-test584 empty=0 -->" in state[0]
    complete = agent.build_parser().parse_args(
        ["finish", "--done", "completed", "--next", "none",
         "--verification", "tests: 10 passed", "--checklist", "all criteria", "--close"])
    assert agent.cmd_finish(complete) == 0
    assert agent.cmd_finish(complete) == 0
    assert len(state) == 2
    assert "sc-close v1" in state[1]
    assert "Verification: tests: 10 passed" in state[1]
    assert "Checklist: all criteria" in state[1]
    assert closed == [584, 584]  # REST closure itself is idempotent
    assert released == [584, 584, 584]


def test_finish_refuses_wrong_ticket_branch_before_fetch(monkeypatch):
    args = agent.build_parser().parse_args([
        "finish", "--done", "work", "--next", "remaining"])
    monkeypatch.setattr(agent, "private_task",
                        lambda: {"issue": 584, "branch": "sc/issue-584-test"})
    calls = []

    def git(*args, **kwargs):
        calls.append(args)
        assert args == ("branch", "--show-current")
        return "develop"

    monkeypatch.setattr(agent, "git", git)
    monkeypatch.setattr(agent, "gh", lambda *args: (_ for _ in ()).throw(
        AssertionError("wrong branch must not contact GitHub")))
    assert agent.cmd_finish(args) == 2
    assert calls == [("branch", "--show-current")]


def test_ship_refuses_primary_checkout_without_a_private_task(monkeypatch, tmp_path, capsys):
    # #688: agents never ship from the owner's clone, even already-committed work.
    _, primary, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", primary)
    commit(primary, "stray.txt", "owner checkout edit\n")
    pushed = []
    monkeypatch.setattr(agent, "git", lambda *args, **kw: pushed.append(args) or "")
    args = agent.build_parser().parse_args(["ship", "--next", "none", "--skip-checks"])
    assert agent.cmd_ship(args) == 2
    assert "primary checkout" in capsys.readouterr().out
    assert pushed == []


def test_ship_checks_run_at_lowest_priority_so_they_never_starve_a_live_cast():
    import sys
    sys.path.insert(0, "scripts")
    import agent
    cmd = agent.polite(["pytest", "-q"])
    assert cmd[-2:] == ["pytest", "-q"]
    assert cmd[:3] == ["nice", "-n", "19"] or not __import__("shutil").which("nice")


def test_ship_recovers_legacy_metadata_from_own_remote_branch(monkeypatch, tmp_path):
    """#3910: preserve published legacy allocations for explicit coordinator handoff."""
    _, first, worker = seed_git(tmp_path)
    branch = "sc/issue-584-legacy"
    run(worker, "checkout", "-b", branch)
    commit(worker, "legacy-feature.txt", "preserve this source\n")
    base = run(worker, "rev-parse", "origin/develop")
    legacy = agent.ship_patch.assign_private_patch(worker, base, 584)
    run(worker, "push", "-u", "origin", branch)
    assert run(worker, "rev-parse", "HEAD") == legacy

    # Another release advanced develop while this PR was open.
    agent.ship_patch.assign_private_patch(first, base, 585)
    run(first, "push", "origin", "develop")
    commit(first, "other-feature.txt", "independent work\n")
    run(first, "push", "origin", "develop")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = {"issue": 584, "branch": branch, "files": []}
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "complete_ticket_pr", lambda *args: pytest.fail("classic merge"))
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    head = run(worker, "rev-parse", "HEAD")
    assert head == legacy
    assert run(worker, "ls-remote", "origin", "refs/heads/" + branch).split()[0] == legacy
    assert run(worker, "show", "HEAD:legacy-feature.txt") == "preserve this source"
    assert "pending_pr" not in task
    assert "PATCH = 52" in run(worker, "show", "HEAD:src/version.py")



def test_deferred_closure_receipt_requires_owner_and_no_newer_work():
    issue = {"title": "Test ticket", "body": "Acceptance: automated only"}
    digest = agent.acceptance_digest(issue)
    sha = "a" * 40
    body = (f"Required tests: tests/test_core.py::test_example\n"
            f"<!-- sc-await-tests v1 issue=584 sha={sha} acceptance={digest} -->")
    receipt = {"id": 1, "body": body, "author_association": "OWNER"}
    released = {"id": 2, "body": "Released: test.\n<!-- sc-release v1 agent=test -->"}
    assert agent.deferred_candidate(584, [released, receipt]) == (sha, digest, body)
    assert agent.deferred_candidate(585, [receipt]) is None
    assert agent.deferred_candidate(584, [dict(receipt, author_association="NONE")]) is None
    assert agent.deferred_candidate(584, [receipt, {"id": 3, "body": "New regression found"}]) is None
    assert agent.acceptance_digest(dict(issue, body="New acceptance")) != digest


GATE_SUITES_RAN = {"Classify release bump": "success", "Regression suite (ubuntu-24.04)": "success",
                   "Regression suite (macos-15)": "success", "Regression suite (windows-2025)": "success",
                   "Regression suite (isolated GTK)": "skipped",
                   "Windows artifact qualification (native and Wine)": "success",
                   "Exact-SHA regression verdict": "success"}


def _gate_gh(payload, jobs):
    def gh(endpoint, *rest):
        if endpoint.endswith("/jobs?per_page=100"):
            return {"jobs": [{"name": n, "conclusion": c} for n, c in jobs.items()]}
        return payload
    return gh


def test_closure_regression_gate_requires_complete_exact_push_evidence(monkeypatch):
    sha = "a" * 40
    run = {"id": 10, "head_sha": sha, "head_branch": "develop", "event": "push",
           "status": "completed", "conclusion": "success"}
    payload = {"workflow_runs": [run], "total_count": 1}
    monkeypatch.setattr(agent, "gh", _gate_gh(payload, GATE_SUITES_RAN))
    assert agent.regression_run(sha).endswith("/actions/runs/10")
    for change in ({"status": "in_progress"}, {"conclusion": "failure"},
                   {"head_sha": "b" * 40}, {"event": "pull_request"}):
        payload["workflow_runs"] = [dict(run, **change)]
        assert agent.regression_run(sha) is None
    payload["workflow_runs"] = [run]
    payload["total_count"] = 2
    assert agent.regression_run(sha) is None


def test_patch_free_pass_gate_run_with_every_suite_skipped_is_not_evidence(monkeypatch):
    """#3551: run 47261795791 (a1f46daad19f) concluded success while every suite was skipped."""
    sha = "a" * 40
    run = {"id": 10, "head_sha": sha, "head_branch": "develop", "event": "push",
           "status": "completed", "conclusion": "success"}
    payload = {"workflow_runs": [run], "total_count": 1}
    free_pass = {"Classify release bump": "success", "Regression suite (${{ matrix.os }})": "skipped",
                 "Regression suite (isolated GTK)": "skipped",
                 "Windows artifact qualification (native and Wine)": "skipped",
                 "Exact-SHA regression verdict": "success"}
    monkeypatch.setattr(agent, "gh", _gate_gh(payload, free_pass))
    assert agent.regression_run(sha) is None
    one_skipped = dict(GATE_SUITES_RAN, **{"Regression suite (macos-15)": "skipped"})
    monkeypatch.setattr(agent, "gh", _gate_gh(payload, one_skipped))
    assert agent.regression_run(sha) is None
    gtk_failed = dict(GATE_SUITES_RAN, **{"Regression suite (isolated GTK)": "failure"})
    monkeypatch.setattr(agent, "gh", _gate_gh(payload, gtk_failed))
    assert agent.regression_run(sha) is None
    monkeypatch.setattr(agent, "gh", _gate_gh(payload, GATE_SUITES_RAN))
    assert agent.regression_run(sha).endswith("/actions/runs/10")


def test_deferred_closure_refuses_new_source_or_active_claim(monkeypatch):
    sha = "a" * 40
    issue = {"title": "Test", "body": "Acceptance", "state": "open"}
    digest = agent.acceptance_digest(issue)
    body = (f"Required tests: tests/test_core.py\n"
            f"<!-- sc-await-tests v1 issue=584 sha={sha} acceptance={digest} -->")
    comments = [{"id": 1, "issue": 584, "created_at": "2026-01-01T00:00:00Z",
                 "author_association": "OWNER", "body": body}]
    monkeypatch.setattr(agent, "load_issue", lambda n: issue)
    monkeypatch.setattr(agent, "issue_comments", lambda n: comments)
    monkeypatch.setattr(agent, "_ancestor", lambda older, newer: True)
    monkeypatch.setattr(agent, "ticket_commits", lambda n: [sha])
    assert agent._closure_ready(584, sha) == (sha, body)
    monkeypatch.setattr(agent, "ticket_commits", lambda n: ["b" * 40])
    assert agent._closure_ready(584, sha) is None
    monkeypatch.setattr(agent, "ticket_commits", lambda n: [sha])
    comments.append({"id": 2, "issue": 584, "created_at": agent.utcnow().isoformat(),
                     "body": "Claim: other\n<!-- sc-claim v1 agent=other ttl=30 files= -->"})
    assert agent._closure_ready(584, sha) is None


def test_reconcile_never_closes_without_actual_attestation(monkeypatch):
    args = agent.build_parser().parse_args(["reconcile", "584", "--close"])
    monkeypatch.setattr(agent, "git", lambda *a, **kw: pytest.fail("must refuse before fetch"))
    assert agent.cmd_reconcile(args) == 2


def test_finish_deferred_requires_named_tests_and_complete_checklist(monkeypatch):
    args = agent.build_parser().parse_args([
        "finish", "--done", "implemented", "--next", "none", "--defer-close"])
    monkeypatch.setattr(agent, "private_task",
                        lambda: {"issue": 584, "branch": "sc/issue-584-test"})
    monkeypatch.setattr(agent, "git", lambda *a, **kw: "sc/issue-584-test")
    assert agent.cmd_finish(args) == 2


def test_reconcile_closes_only_after_review_and_recheck(monkeypatch):
    sha = "a" * 40
    ready = (sha, "Required tests: tests/test_core.py")
    run = "https://github.com/gmanldn/smoothcast/actions/runs/10"
    calls = []
    monkeypatch.setattr(agent, "git", lambda *a, **kw: sha)
    monkeypatch.setattr(agent, "_ancestor", lambda *a: True)
    monkeypatch.setattr(agent, "regression_run", lambda s: run)
    monkeypatch.setattr(agent.closure_evidence, "fetch_reports", lambda *a: {
        platform: [("tests.test_core", "test_example", "passed")]
        for platform in agent.closure_evidence.PLATFORMS})
    monkeypatch.setattr(agent, "_closure_ready", lambda *a, **kw: ready)
    monkeypatch.setattr(agent, "cmd_claim", lambda a: calls.append("claim") or 0)
    monkeypatch.setattr(agent, "gh", lambda *a: calls.append("record") or {"id": 10})
    monkeypatch.setattr(agent, "close_issue", lambda n: calls.append("close"))
    monkeypatch.setattr(agent, "release", lambda *a: calls.append("release"))
    args = agent.build_parser().parse_args([
        "reconcile", "584", "--tested-sha", sha])
    assert agent.cmd_reconcile(args) == 0 and calls == []
    args = agent.build_parser().parse_args([
        "reconcile", "584", "--tested-sha", sha, "--close",
        "--verification", "Required tests: 10 passed; JUnit reviewed"])
    assert agent.cmd_reconcile(args) == 0
    assert calls == ["claim", "record", "close", "release"]
    calls.clear()
    monkeypatch.setattr(agent, "_closure_ready",
                        lambda *a, **kw: None if kw.get("own_claim") else ready)
    assert agent.cmd_reconcile(args) == 3
    assert calls == ["claim", "release"]


def _ship_with_head_red(monkeypatch, tmp_path, base_run):
    """Ship a commit whose selected test fails at head; *base_run* fakes the exact-base pytest run.

    Only the base pytest process is faked: the merge-base, the temporary base
    worktree, the per-test classification and the cache are all real (#3449).
    """
    remote, _first, worker = seed_git(tmp_path)
    node = "tests/test_x.py::test_existing"
    commit(worker, "tests/test_x.py", "def test_existing():\n    assert False\n")
    run(worker, "push", "-q", "origin", "develop")
    base = run(worker, "rev-parse", "HEAD")
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    handovers = []
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: handovers.append(args) or True)
    integrate = github_pr(monkeypatch, worker, remote)
    def plan(changed, tests, extra=(), skip=()):
        assert not skip
        return [("pytest (1 files)", ["pytest"])]

    monkeypatch.setattr(agent, "plan_checks", plan)
    monkeypatch.setattr(agent, "run_headless_check", lambda *args: (subprocess.CompletedProcess(
        ["pytest"], 1, stdout=f"FAILED {node} - assert False\n", stderr=""), ""))
    monkeypatch.setattr(agent, "unquarantined", lambda ids: ids)
    seen = []

    def runner(cmd, cwd):
        seen.append(run(Path(cwd), "rev-parse", "HEAD"))
        return base_run(node)

    monkeypatch.setattr(agent.regression_attribution, "_default_runner", runner)
    commit(worker, "feature.txt", "independent improvement\n")
    args = agent.build_parser().parse_args(["ship", "--next", "review"])
    code = agent.cmd_ship(args)
    if code == 7:
        assert task["pending_pr"]["queued"] is True
        assert run(remote, "rev-parse", "develop") == base
        assert not handovers
        integrate()
        code = agent.cmd_ship(args)
    return code, worker, handovers, node, base, seen


def test_proven_unowned_baseline_red_does_not_block_integration(monkeypatch, tmp_path, capsys):
    code, worker, handovers, node, base, seen = _ship_with_head_red(
        monkeypatch, tmp_path, lambda node: (1, f"FAILED {node} - assert False\n", ""))
    out = capsys.readouterr().out
    assert code == 0, out
    assert seen == [base]  # ran at the exact base commit, not a moving ref
    assert run(worker, "show", "origin/develop:feature.txt") == "independent improvement"
    assert "baseline red" in handovers[-1][3] and node in handovers[-1][3]
    assert base[:12] in handovers[-1][3]
    assert f"baseline red (nonblocking, recorded): {node}" in out
    assert "YOUR failures" not in out


def test_test_passing_at_base_but_red_at_head_blocks(monkeypatch, tmp_path, capsys):
    code, worker, handovers, node, base, seen = _ship_with_head_red(
        monkeypatch, tmp_path, lambda node: (0, f"PASSED {node}\n", ""))
    out = capsys.readouterr().out
    assert code == 1 and not handovers
    assert f"{node}: passes at base {base[:12]}" in out and "YOUR failures" in out
    assert subprocess.run(["git", "-C", str(worker), "cat-file", "-e", "origin/develop:feature.txt"],
                          capture_output=True).returncode  # nothing integrated


def test_changed_failure_at_head_blocks_even_when_base_is_red(monkeypatch, tmp_path, capsys):
    code, _worker, handovers, node, _base, _seen = _ship_with_head_red(
        monkeypatch, tmp_path, lambda node: (1, f"FAILED {node} - assert 3 > 2\n", ""))
    out = capsys.readouterr().out
    assert code == 1 and not handovers
    assert "the failure changed" in out and "assert 3 > 2" in out


def test_unestablished_base_result_fails_closed_naming_tests_and_reason(monkeypatch, tmp_path, capsys):
    code, _worker, handovers, node, _base, _seen = _ship_with_head_red(
        monkeypatch, tmp_path, lambda node: (None, "", "no host test permit within 600s"))
    out = capsys.readouterr().out
    assert code == 1 and not handovers
    assert "BASELINE UNPROVEN" in out and f"{node}: no host test permit within 600s" in out
    assert "YOUR failures" not in out


@pytest.mark.parametrize("base,head", [("main", "a"*40), ("develop", "b"*40)])
def test_complete_ticket_pr_refuses_wrong_target_or_head(monkeypatch, base, head):
    branch = "sc/issue-584-test"
    sha = "a" * 40
    task = {"issue": 584, "branch": branch,
            "pending_pr": {"queued": True, "sha": sha, "pr": 42}}
    receipt = dict(task["pending_pr"])
    calls = []

    def fake_git(*args, **kwargs):
        if args[0] == "branch":
            return branch
        if args[0] == "rev-parse":
            return sha
        return ""

    def fake(*args):
        calls.append(args)
        assert args[:2] == ("pr", "view")
        payload = {"number": 42, "baseRefName": base, "headRefName": branch,
                   "headRefOid": head, "state": "OPEN", "isCrossRepository": False,
                   "isDraft": False, "labels": [], "autoMergeRequest": None}
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")

    monkeypatch.setattr(agent, "git", fake_git)
    monkeypatch.setattr(agent, "gh_cli", fake)
    monkeypatch.setattr(agent, "remote_branch_tip", lambda _branch: ("absent", ""))
    monkeypatch.setattr(agent, "persist_private_task", lambda t: pytest.fail("receipt changed"))
    assert agent.resume_queued_shipment(task) == 7
    assert task["pending_pr"] == receipt
    assert len(calls) == 1


def test_start_reuses_confirmed_claim_ledger_for_brief(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Reuse evidence", "body": "Edit src/cli.py", "state": "open"})
    def claim(args):
        args.confirmed_comments = [{"id": 10, "issue": 584,
                                    "created_at": "2026-01-01T00:00:00Z",
                                    "body": "Progress: already implemented the parser"}]
        return 0
    monkeypatch.setattr(agent, "cmd_claim", claim)
    monkeypatch.setattr(agent, "issue_comments", lambda n: pytest.fail("duplicate ledger read"))
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 0
    target = next((tmp_path / "worktrees").glob("smoothcast-issue-584-*"))
    admin = Path(run(target, "rev-parse", "--absolute-git-dir"))
    assert "already implemented the parser" in (admin / "sc-agent-brief.md").read_text()

def test_start_losing_worker_does_not_scan_worktrees(monkeypatch):
    ticket = {"title": "Contended", "body": "Edit src/cli.py", "state": "open"}
    reads = []
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs: "a" * 40)
    def load(number):
        reads.append(number)
        return ticket
    def claim(args):
        assert args.fresh_issue is ticket
        args.retry_selection = True
        return 3
    monkeypatch.setattr(agent, "load_issue", load)
    monkeypatch.setattr(agent, "cmd_claim", claim)
    monkeypatch.setattr(agent, "resumable_worktree",
                        lambda *args: pytest.fail("worktree scan before winning lease"))
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 3
    assert reads == [584]


def test_start_scans_for_resume_only_after_confirmed_lease(monkeypatch, tmp_path):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    ticket = {"title": "Resume", "body": "Edit src/cli.py", "state": "open"}
    events = []
    def load(number):
        events.append("read")
        return ticket
    def claim(args):
        assert args.fresh_issue is ticket
        events.append("claim")
        args.confirmed_comments = []
        return 0
    def resume(number, remote):
        events.append("resume")
        return None
    monkeypatch.setattr(agent, "load_issue", load)
    monkeypatch.setattr(agent, "cmd_claim", claim)
    monkeypatch.setattr(agent, "resumable_worktree", resume)
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 0
    assert events == ["read", "claim", "resume"]



@pytest.mark.parametrize("source_conflict", [False, True])
def test_stale_pr_reallocates_patch_in_one_ship(monkeypatch, tmp_path, source_conflict):
    """Even a conflicting source is queued unchanged; only the coordinator resolves it."""
    remote, winner, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *a, **kw: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *a: pytest.fail("not integrated"))
    state = queue_pr(monkeypatch, remote, task)
    name = "shared.txt" if source_conflict else "worker.txt"
    commit(worker, name, "worker\n")
    source = run(worker, "rev-parse", "HEAD")
    commit(winner, "shared.txt" if source_conflict else "winner.txt", "winner\n")
    base = run(winner, "rev-parse", "origin/develop")
    agent.ship_patch.assign_shipment_patch(winner, base)
    run(winner, "push", "-q", "origin", "develop")
    tip = run(remote, "rev-parse", "develop")
    assert agent.cmd_ship(agent.build_parser().parse_args(["ship", "--skip-checks"])) == 7
    assert state["creates"] == state["labels"] == 1
    assert run(remote, "rev-parse", "develop") == tip
    assert run(remote, "rev-parse", f"refs/heads/{task['branch']}") == source
    assert run(worker, "rev-parse", "HEAD") == source
    assert run(worker, "show", f"HEAD:{name}") == "worker"
    assert "PATCH = 51" in run(worker, "show", "HEAD:src/version.py")


def test_current_pending_pr_is_not_reallocated(monkeypatch, tmp_path):
    remote, _, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *a, **kw: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    state = queue_pr(monkeypatch, remote, task)
    commit(worker, "feature.txt", "pending\n")
    original = run(worker, "rev-parse", "HEAD")
    tip = run(remote, "rev-parse", "develop")
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    receipt = dict(task["pending_pr"])
    assert agent.cmd_ship(args) == 7
    assert state["creates"] == state["labels"] == 1
    assert task["pending_pr"] == receipt
    assert receipt["sha"] == original
    assert run(remote, "rev-parse", f"refs/heads/{task['branch']}") == original
    assert run(remote, "rev-parse", "develop") == tip


@pytest.mark.parametrize("key,integrated", [
    ("pending_pr", False), ("pending_push", False), ("pending_handover", True),
])
def test_start_recovers_pending_receipt_on_original_branch(monkeypatch, tmp_path, key, integrated):
    _, first, _ = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", first)
    monkeypatch.setattr(agent, "cmd_claim", lambda args: 0)
    monkeypatch.setattr(agent, "load_issue", lambda n: {
        "title": "Resume delivery", "body": "Edit src/cli.py", "state": "open"})
    monkeypatch.setattr(agent, "gh", lambda *args: [])
    pool = tmp_path / "worktrees"
    pool.mkdir()
    existing = _ticket_worktree_with_unpushed_work(first, pool, "pending")
    sha = agent.ship_patch.assign_shipment_patch(existing, run(first, "rev-parse", "origin/develop"))
    branch = run(existing, "branch", "--show-current")
    run(existing, "push", "-q", "origin", f"HEAD:{branch}")
    if integrated:
        run(existing, "push", "-q", "origin", "HEAD:develop")
    admin = Path(run(existing, "rev-parse", "--absolute-git-dir"))
    marker = admin / "sc-agent-task.json"
    receipt = {"sha": sha, "files": ["carry.txt"], "verification": "not run (unverified)",
               "next": "verify delivery"}
    marker.write_text(json.dumps({"issue": 584, "branch": branch, "files": ["src/old.py"],
                                  key: receipt}), encoding="utf-8")
    _ticket_worktree_with_unpushed_work(first, pool, "newer")
    recovered = []

    def resume(target, identity, pending):
        assert target == existing
        assert pending == receipt
        journal = json.loads(marker.read_text())
        assert journal[key] == receipt and journal["branch"] == branch
        assert set(journal["files"]) == {"src/cli.py", "src/old.py"}
        assert (admin / "sc-agent-id").read_text().strip() == identity
        recovered.append(target)
        return 7

    monkeypatch.setattr(agent, "resume_delivery", resume)
    assert agent.cmd_start(agent.build_parser().parse_args(["start", "584"])) == 7
    assert recovered == [existing]
    assert len(list(pool.glob("smoothcast-issue-584-*"))) == 2
    assert run(existing, "rev-parse", "HEAD") == sha


def test_finish_retries_stale_pending_pr_without_releasing_on_conflict(monkeypatch):
    task = {"issue": 584, "branch": "sc/issue-584-test",
            "pending_pr": {"sha": "a" * 40, "next": "more work",
                           "verification": "not run (unverified)"}}
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *args, **kwargs:
                        task["branch"] if args[0] == "branch" else "")
    monkeypatch.setattr(agent, "pending_pr_freshness", lambda task: "stale")
    monkeypatch.setattr(agent, "release", lambda *a: pytest.fail("must retain claim"))
    calls = []

    def retry(args):
        calls.append(args)
        return 4

    monkeypatch.setattr(agent, "cmd_ship", retry)
    args = agent.build_parser().parse_args(["finish", "--done", "work", "--next", "remaining"])
    assert agent.cmd_finish(args) == 4
    assert len(calls) == 1 and calls[0].skip_checks and calls[0].next == "more work"
    assert "pending_pr" in task


@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize("legacy_env", [None, "0", "1"])
def test_queued_ship_preserves_source_and_recovers_exact_merge(monkeypatch, tmp_path, stale, legacy_env, capsys):
    if legacy_env is None:
        monkeypatch.delenv("SC_INTEGRATION_QUEUE", raising=False)
    else:
        monkeypatch.setenv("SC_INTEGRATION_QUEUE", legacy_env)
    remote, coordinator, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    branch = task["branch"]
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "complete_ticket_pr", lambda *args: pytest.fail("independent merge"))
    commit(worker, "queued.txt", "source\n")
    source = run(worker, "rev-parse", "HEAD")
    if stale:
        commit(coordinator, "incoming.txt", "independent\n")
        run(coordinator, "push", "-q", "origin", "develop")
    monkeypatch.setattr(agent, "merge_origin_develop",
                        lambda *a: pytest.fail("source-only submission must not merge develop"))
    state = {"number": 9, "headRefName": branch, "headRefOid": source,
             "baseRefName": "develop", "isCrossRepository": False,
             "isDraft": False, "state": "OPEN", "labels": [], "autoMergeRequest": None}
    created = []
    labels = []
    handovers = []

    def fake(*args):
        cmd = args[:2]
        if cmd == ("pr", "list"):
            payload = [] if not created else [{"number": 9, "headRefOid": source}]
        elif cmd == ("pr", "create"):
            assert task["pending_pr"]["sha"] == source
            assert run(remote, "rev-parse", f"refs/heads/{branch}") == source
            created.append(9)
            return subprocess.CompletedProcess(args, 0, "https://example.invalid/pull/9", "")
        elif cmd == ("pr", "view"):
            payload = state
        elif cmd == ("pr", "edit"):
            assert task["pending_pr"]["pr"] == 9
            labels.append(9)
            # Model a successful transport acknowledgement with no durable
            # label on the first stale-base attempt; recovery must retry.
            if not stale or len(labels) > 1:
                state["labels"] = [{"name": agent.QUEUE_LABEL}]
            return subprocess.CompletedProcess(args, 0, "", "")
        else:
            pytest.fail(f"unexpected GH call: {args}")
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")

    monkeypatch.setattr(agent, "gh_cli", fake)
    monkeypatch.setattr(agent, "publish_ship_handover",
                        lambda *args: handovers.append(args) or len(handovers) > 1)
    args = agent.build_parser().parse_args(["ship", "--skip-checks"])
    assert agent.cmd_ship(args) == 7
    assert run(worker, "rev-parse", "HEAD") == source
    assert "PATCH = 51" in run(worker, "show", "HEAD:src/version.py")
    output = capsys.readouterr().out
    if stale:
        assert "handoff not confirmed" in output
        assert "handed to serial integration" not in output
        assert task["pending_pr"]["pr"] == 9
    else:
        assert "handed to serial integration" in output
    assert agent.cmd_ship(agent.build_parser().parse_args(["ship"])) == 7
    assert "handed to serial integration" in capsys.readouterr().out
    assert created == [9] and labels == ([9, 9] if stale else [9])
    # A distinct coordinator allocates the version and integrates the source.
    base = run(coordinator, "rev-parse", "HEAD")
    run(coordinator, "fetch", "-q", "origin", branch)
    run(coordinator, "checkout", "-qb", "allocation", base)
    run(coordinator, "merge", "--no-ff", "-qm", "Merge queued source", "FETCH_HEAD")
    head = agent.ship_patch.assign_shipment_patch(coordinator, base)
    run(coordinator, "push", "-q", "origin", f"HEAD:{branch}")
    run(coordinator, "checkout", "-q", "develop")
    run(coordinator, "merge", "--no-ff", "-qm", "Merge queued PR (Refs #584)", head)
    merge = run(coordinator, "rev-parse", "HEAD")
    run(coordinator, "push", "-q", "origin", "develop")
    state.update(state="MERGED", headRefOid=head, mergeCommit={"oid": merge})
    # A failed handover after local fast-forward must be retryable.
    assert agent.cmd_ship(args) == 7
    assert run(worker, "rev-parse", "HEAD") == merge
    assert task["pending_pr"]["merge_sha"] == merge
    assert agent.cmd_ship(args) == 0
    assert "pending_pr" not in task
    assert len(handovers) == 2 and all(row[1] == merge for row in handovers)
    assert "integrated tree UNVERIFIED" in handovers[-1][3]
    assert "PATCH = 52" in run(worker, "show", "HEAD:src/version.py")
    assert (worker / "queued.txt").read_text() == "source\n"
    if stale:
        assert (worker / "incoming.txt").read_text() == "independent\n"


def test_queued_receipt_never_enters_legacy_reallocation(monkeypatch):
    task = {"issue": 584, "branch": "sc/issue-584-queue",
            "pending_pr": {"queued": True, "sha": "a" * 40, "pr": 9}}
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "git", lambda *args, **kw: task["branch"])
    monkeypatch.setattr(agent, "resume_queued_shipment", lambda t: 7)
    monkeypatch.setattr(agent, "resume_pending_shipment", lambda t: pytest.fail("legacy reallocation"))
    assert agent.cmd_ship(agent.build_parser().parse_args(["ship"])) == 7


def test_owner_tested_notice_never_supersedes_a_deferred_receipt():
    issue = {"title": "Test ticket", "body": "Acceptance: automated only"}
    digest = agent.acceptance_digest(issue)
    sha, tested = "a" * 40, "c" * 40
    body = (f"Required tests: tests/test_core.py::test_example\n"
            f"<!-- sc-await-tests v1 issue=584 sha={sha} acceptance={digest} -->")
    receipt = {"id": 1, "body": body, "author_association": "OWNER"}
    notice = {"id": 2, "author_association": "OWNER",
              "body": f"Tested: develop `{tested[:12]}` passed.\nEvidence: RUN\n"
                      f"<!-- sc-tested v1 issue=584 sha={tested} -->\n"}
    assert agent.deferred_candidate(584, [receipt, notice]) == (sha, digest, body)
    # A spoofed notice, or one carrying other text first, still supersedes the receipt.
    assert agent.deferred_candidate(584, [receipt, dict(notice, author_association="NONE")]) is None
    assert agent.deferred_candidate(584, [receipt, dict(notice, body="Bug!\n" + notice["body"])]) is None


def _qualify_gh(sha, jobs, *, run=None):
    run = run or {"id": 77, "head_sha": sha, "head_branch": "develop", "event": "workflow_dispatch",
                  "status": "completed", "conclusion": "success"}

    def gh(endpoint, *rest):
        if endpoint.startswith(f"repos/{agent.REPO}/actions/workflows/{agent.QUALIFY_WORKFLOW}/runs"):
            return {"workflow_runs": [run], "total_count": 1}
        if endpoint.startswith(f"repos/{agent.REPO}/actions/runs/{run['id']}/jobs"):
            return {"jobs": [{"name": n, "conclusion": c} for n, c in jobs.items()]}
        return {"workflow_runs": [], "total_count": 0}
    return gh


GREEN_QUALIFY_JOBS = {
    "Plan qualification": "success",
    "Regressions / Regression suite (ubuntu-24.04)": "success",
    "Regressions / Regression suite (macos-15)": "success",
    "Regressions / Regression suite (windows-2025)": "success",
    "Verify / Fast syntax": "success",
    agent.QUALIFY_PROMOTE_JOB: "success",
    "Mark covered tickets tested": "success",
}


def test_green_qualification_run_is_closure_evidence_only_if_every_lane_ran(monkeypatch):
    sha = "a" * 40
    monkeypatch.setattr(agent, "gh", _qualify_gh(sha, GREEN_QUALIFY_JOBS))
    assert agent.regression_run(sha) == f"https://github.com/{agent.REPO}/actions/runs/77"
    # A superseded or already-promoted head ends "success" with its lanes skipped.
    skipped = {"Plan qualification": "success", agent.QUALIFY_PROMOTE_JOB: "skipped",
               "Regressions / Regression suite (ubuntu-24.04)": "skipped"}
    for jobs in (skipped,
                 {k: v for k, v in GREEN_QUALIFY_JOBS.items() if "macos" not in k and "windows" not in k},
                 dict(GREEN_QUALIFY_JOBS, **{"Verify / Fast syntax": "failure"})):
        monkeypatch.setattr(agent, "gh", _qualify_gh(sha, jobs))
        assert agent.qualification_run(sha) is None
    for change in ({"head_sha": "b" * 40}, {"event": "pull_request"}, {"head_branch": "test"},
                   {"conclusion": "failure"}):
        run = {"id": 77, "head_sha": sha, "head_branch": "develop", "event": "push",
               "status": "completed", "conclusion": "success", **change}
        monkeypatch.setattr(agent, "gh", _qualify_gh(sha, GREEN_QUALIFY_JOBS, run=run))
        assert agent.qualification_run(sha) is None


def test_baseline_promoted_red_run_is_closure_evidence_only_if_it_really_promoted(monkeypatch):
    """#3697: lanes red on baseline-known ids still promoted; any doubt stays WAIT."""
    sha = "a" * 40
    red = {"conclusion": "failure"}
    run = {"id": 77, "head_sha": sha, "head_branch": "develop", "event": "schedule",
           "status": "completed", **red}
    jobs = dict(GREEN_QUALIFY_JOBS, **{"Regressions / Regression suite (ubuntu-24.04)": "failure",
                                       "Verify / Fast syntax": "failure"})
    monkeypatch.setattr(agent, "gh", _qualify_gh(sha, jobs, run=run))
    assert agent.qualification_run(sha) == f"https://github.com/{agent.REPO}/actions/runs/77"
    for bad in ({agent.QUALIFY_PROMOTED_JOB: "skipped"}, {agent.QUALIFY_PROMOTE_JOB: "failure"},
                {"Regressions / Regression suite (macos-15)": "cancelled"},
                {"Regressions / Regression suite (windows-2025)": "skipped"},
                {"Verify / Fast syntax": "timed_out"}):
        monkeypatch.setattr(agent, "gh", _qualify_gh(sha, dict(jobs, **bad), run=run))
        assert agent.qualification_run(sha) is None
    cancelled_run = dict(run, conclusion="cancelled")
    monkeypatch.setattr(agent, "gh", _qualify_gh(sha, jobs, run=cancelled_run))
    assert agent.qualification_run(sha) is None


def _sweep(monkeypatch, *, head, promoted, ready_for):
    calls = []
    run = f"https://github.com/{agent.REPO}/actions/runs/77"

    def git(*args, **kw):
        if args[:2] == ("rev-parse", "origin/develop"):
            return head
        if args[:1] == ("rev-parse",):
            return promoted
        return ""

    monkeypatch.setattr(agent, "git", git)
    monkeypatch.setattr(agent, "_ancestor", lambda *a: True)
    monkeypatch.setattr(agent, "regression_run", lambda s: None)
    monkeypatch.setattr(agent, "qualification_run", lambda s: run if s == promoted else None)
    monkeypatch.setattr(agent, "latest_ticket_commits", lambda *a: {})
    def receipt_reports(repo, sha, rid):
        calls.append(("reports", sha, rid))
        result = agent.closure_evidence.SnapshotReports(2, repository=repo, sha=sha, run_id=rid)
        result.update({platform: [("tests.test_core", "test_example", "passed")]
                       for platform in agent.closure_evidence.PLATFORMS})
        return result

    monkeypatch.setattr(agent, "snapshot_attempt_matches", lambda *a: True)
    monkeypatch.setattr(agent.closure_evidence, "fetch_reports", receipt_reports)
    monkeypatch.setattr(agent.closure_evidence, "fetch_snapshot_reports", receipt_reports)
    def closure_ready(n, tested, **kw):
        ready = ready_for.get(n) if tested == promoted else None
        if ready is None:
            return None
        source, body = ready
        return source, body + f"\n<!-- sc-await-tests v1 issue={n} sha={source} acceptance={'f' * 64} -->"

    monkeypatch.setattr(agent, "_closure_ready", closure_ready)
    monkeypatch.setattr(agent, "cmd_claim", lambda a: calls.append(("claim", a.number)) or 0)
    def post_receipt(*args):
        calls.append(("record",))
        if args and str(args[-1]).startswith("body="):
            calls.append(("receipt-body", args[-1][5:]))
        return {"id": 10}

    monkeypatch.setattr(agent, "gh", post_receipt)
    monkeypatch.setattr(agent, "close_issue", lambda n: calls.append(("close", n)))
    monkeypatch.setattr(agent, "release", lambda n, *a: calls.append(("release", n)))
    # A green run on develop's newer head can be absent: regression_run(head) is None.
    monkeypatch.setattr(agent, "regression_run", lambda s: run if s == promoted else None)
    return calls


def test_close_tested_sweep_closes_every_finished_ticket_from_the_test_tip(monkeypatch, capsys):
    head, promoted, source = "d" * 40, "c" * 40, "a" * 40
    ready = (source, "Required tests: tests/test_core.py")
    calls = _sweep(monkeypatch, head=head, promoted=promoted,
                   ready_for={584: ready, 600: ready})
    args = agent.build_parser().parse_args(["reconcile", "584", "585", "600", "--close-tested"])
    assert agent.cmd_reconcile(args) == 0
    assert ("reports", promoted, 77) in calls
    assert [c for c in calls if c[0] == "close"] == [("close", 584), ("close", 600)]
    assert ("close", 585) not in calls  # unfinished: no deferred receipt
    assert calls.count(("reports", promoted, 77)) == 1  # JUnit fetched once per sweep
    out = capsys.readouterr().out
    assert "closed 2 finished and tested ticket(s): #584 #600" in out


def test_close_tested_skips_tickets_whose_tests_did_not_pass_and_rejects_mixed_modes(monkeypatch, capsys):
    head, promoted, source = "d" * 40, "c" * 40, "a" * 40
    calls = _sweep(monkeypatch, head=head, promoted=promoted,
                   ready_for={584: (source, "Required tests: tests/test_missing.py")})
    args = agent.build_parser().parse_args(["reconcile", "584", "--close-tested"])
    assert agent.cmd_reconcile(args) == 0
    assert not [c for c in calls if c[0] in ("claim", "close")]
    assert "WAIT" in capsys.readouterr().out
    args = agent.build_parser().parse_args(["reconcile", "584", "--close", "--close-tested",
                                            "--verification", "x passed"])
    assert agent.cmd_reconcile(args) == 2


def test_qualification_evidence_job_names_match_the_workflows():
    # A rename here would silently stop every --close-tested closure.
    workflows = agent.ROOT / ".github" / "workflows"
    qualify = (workflows / agent.QUALIFY_WORKFLOW).read_text(encoding="utf-8")
    gate = (workflows / "develop-regressions.yml").read_text(encoding="utf-8")
    assert f"    name: {agent.QUALIFY_PROMOTE_JOB}\n" in qualify
    assert "  regressions:\n    name: Regressions\n" in qualify
    # The native Mac advisory lane deliberately has a distinct name: a
    # continued-on-error job must never masquerade as a required native pass.
    assert (
        "    name: ${{ matrix.os == 'macos-15' && "
        "needs.classify.outputs.macos_advisory == 'true' && "
        "'Native macOS advisory (2.7.0)' || "
        "format('Regression suite ({0})', matrix.os) }}\n"
    ) in gate
    assert "name: regressions-${{ github.sha }}-${{ matrix.os }}" in gate


@pytest.mark.parametrize("prefix", ["", "Regressions / "])
def test_native_macos_advisory_is_not_strict_native_evidence(prefix):
    jobs = [
        {"name": f"{prefix}Regression suite ({runner})", "conclusion": "success"}
        for runner in agent.closure_evidence.PLATFORMS.values()
    ]
    assert agent.results_pass(jobs, prefix)
    for job in jobs:
        if job["name"] == f"{prefix}Regression suite (macos-15)":
            job["name"] = f"{prefix}Native macOS advisory (2.7.0)"
            break
    else:
        pytest.fail("native macOS suite missing from required evidence contract")
    assert not agent.results_pass(jobs, prefix)


@pytest.mark.parametrize("expires", [0, 1, 9999999999])
def test_enrolled_clone_queues_without_network_probe(monkeypatch, expires):
    monkeypatch.delenv("SC_INTEGRATION_QUEUE", raising=False)
    monkeypatch.setattr(agent, "coordinator_lease", lambda: {"holder": "host:1", "expires": expires})
    monkeypatch.setattr(agent, "refresh_coordinator_lease", lambda: pytest.fail("redundant remote probe"))
    assert agent.use_integration_queue()


def test_first_coordinator_observation_enrols_clone(monkeypatch):
    observations = iter([None, {"holder": "host:1", "expires": 0}])
    monkeypatch.setattr(agent, "coordinator_lease", lambda: next(observations))
    monkeypatch.setattr(agent, "refresh_coordinator_lease", lambda: True)
    assert agent.coordinator_configured()


def test_unenrolled_clone_uses_mandatory_queue(monkeypatch):
    monkeypatch.delenv("SC_INTEGRATION_QUEUE", raising=False)
    monkeypatch.setattr(agent, "coordinator_lease", lambda: None)
    monkeypatch.setattr(agent, "refresh_coordinator_lease", lambda: False)
    assert agent.use_integration_queue()


@pytest.mark.parametrize("policy,explicit,expected", [
    ("0", False, True), ("1", False, True), ("0", True, True),
    ("unexpected", False, True),
])
def test_queue_policy_cannot_restore_classic(monkeypatch, policy, explicit, expected):
    monkeypatch.setenv("SC_INTEGRATION_QUEUE", policy)
    monkeypatch.setattr(agent, "coordinator_configured", lambda: pytest.fail("unneeded discovery"))
    assert agent.use_integration_queue(explicit) is expected


@pytest.mark.parametrize("payload", ['{}', '{"holder":"", "expires":0}',
                                   '{"holder":"h","expires":true}',
                                   '{"holder":"h","expires":-1}', 'not-json'])
def test_invalid_coordinator_observation_is_not_enrolment(monkeypatch, payload):
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a, 0, payload, ""))
    assert agent.coordinator_lease() is None


def test_optional_skipped_gtk_and_advisory_sweep_do_not_hide_portable_green(monkeypatch):
    sha = "a" * 40
    jobs = dict(GREEN_QUALIFY_JOBS, **{
        "Regressions / Regression suite (isolated GTK)": "skipped",
        "Close verified tickets (advisory)": "failure"})
    monkeypatch.setattr(agent, "gh", _qualify_gh(sha, jobs))
    assert agent.qualification_run(sha) == f"https://github.com/{agent.REPO}/actions/runs/77"
    jobs["Regressions / Regression suite (windows-2025)"] = "skipped"
    monkeypatch.setattr(agent, "gh", _qualify_gh(sha, jobs))
    assert agent.qualification_run(sha) is None


@pytest.mark.parametrize("browser_job", ["Browser journeys (advisory evidence)",
                                        "Browser journeys (release evidence)",
                                        *(f"Browser shard ({i})" for i in range(1, 5))])
def test_browser_journey_red_does_not_hide_portable_ticket_evidence(monkeypatch, browser_job):
    """Ordinary staging may promote with browser red; strict staging may not."""
    sha = "a" * 40
    jobs = dict(GREEN_QUALIFY_JOBS, **{browser_job: "failure",
                                      "Strict release qualification verdict": "failure"})
    run = {"id": 77, "head_sha": sha, "head_branch": "develop", "event": "schedule",
           "status": "completed", "conclusion": "failure"}
    monkeypatch.setattr(agent, "gh", _qualify_gh(sha, jobs, run=run))
    assert agent.qualification_run(sha) == f"https://github.com/{agent.REPO}/actions/runs/77"
    jobs[agent.QUALIFY_PROMOTE_JOB] = "failure"
    monkeypatch.setattr(agent, "gh", _qualify_gh(sha, jobs, run=run))
    assert agent.qualification_run(sha) is None


def test_browser_release_job_exposes_actual_result_and_strict_promotion_requires_it():
    workflow = (agent.ROOT / ".github/workflows/qualify-test.yml").read_text()
    job = workflow.split("  browser-journeys:\n", 1)[1].split("\n\n", 1)[0]
    assert f"name: {agent.closure_evidence.BROWSER_JOB}" in job
    assert "continue-on-error" not in job and "needs: [plan, browser-shards]" in job
    shards = workflow.split("  browser-shards:\n", 1)[1].split("\n  # Keep the existing named gate", 1)[0]
    assert "needs: plan" in shards and "fail-fast: false" in shards
    assert "continue-on-error" not in shards
    assert "scripts/ci/major_browser_smoke.py --shard" in shards
    assert "browser-piece-${{ github.sha }}.${{ github.run_attempt }}.${{ matrix.shard }}" in shards
    assert "scripts/ci/major_browser_smoke.py --merge-shards" in job
    assert "SHARDS: ${{ needs.browser-shards.result }}" in job
    assert 'test "$SHARDS" = success' in job
    assert "pattern: browser-piece-${{ github.sha }}.${{ github.run_attempt }}.*" in job
    assert "name: browser-journeys-${{ github.sha }}" in job and "if: always()" in job
    promote = workflow.split("  promote:\n", 1)[1].split("\n  mark:", 1)[0]
    assert "needs: [plan, regressions, verify, browser-journeys, strict-release]" in promote
    assert 'if [ "$STRICT" = "--strict" ]' in promote
    blocked = promote.split('printf \'promoted=false\\nknown_red=0\\n\'', 1)[1]
    assert "exit 1" in blocked.split("fi", 1)[0]


def test_automatic_closure_prefers_full_test_tip_over_identity_only_head(monkeypatch):
    head, promoted, source = "d" * 40, "c" * 40, "a" * 40
    calls = _sweep(monkeypatch, head=head, promoted=promoted,
                   ready_for={584: (source, "Required tests: tests/test_core.py")})
    monkeypatch.setattr(agent, "regression_run", lambda s:
                        f"https://github.com/{agent.REPO}/actions/runs/{77 if s == promoted else 88}")
    assert agent.cmd_reconcile(agent.build_parser().parse_args(
        ["reconcile", "584", "--close-tested"])) == 0
    assert ("reports", promoted, 77) in calls
    assert ("close", 584) in calls


def test_qualification_workflow_closes_from_its_own_snapshot_evidence():
    """#3766: closure judges THIS run's JUnit at its snapshot, not the lagging test tip."""
    workflow = (agent.ROOT / ".github/workflows/qualify-test.yml").read_text()
    job = workflow.split("\n  close-tested:\n", 1)[1].split("\n  # ", 1)[0]
    assert "name: Close verified tickets (advisory)" in job and "continue-on-error: true" in job
    assert "needs: [plan, regressions, verify, browser-journeys]" in job
    assert "always() && !cancelled() && needs.plan.outputs.qualify == 'true'" in job
    assert "contains(fromJSON(" not in job
    assert "pattern: '*-${{ github.sha }}-*'" in job
    assert 'promote_test.py held --partial-receipts --from "$PREVIOUS_TEST" --sha "$GITHUB_SHA"' in job
    assert 'reconcile --close-tested --limit 100 --tested-sha "$GITHUB_SHA"' in job
    assert '--run-id "$GITHUB_RUN_ID" --hold "$held"' in job
    # Fail closed: the hold defaults to every ticket unless scoping printed a held= line.
    assert job.index("held=all") < job.index("promote_test.py held")
    assert '--tested-sha "$PREVIOUS_TEST"' not in workflow


def _snapshot_gh(sha, states, *, run=None):
    run = run or {"id": 77, "head_sha": sha, "head_branch": "develop", "event": "push",
                  "path": ".github/workflows/qualify-test.yml", "status": "in_progress"}

    def gh(endpoint, *rest):
        if endpoint == f"repos/{agent.REPO}/actions/runs/77":
            return run
        if endpoint.startswith(f"repos/{agent.REPO}/actions/runs/77/jobs"):
            return {"jobs": [{"name": n, "status": s, "conclusion": c} for n, (s, c) in states.items()]}
        return {}
    return gh


SNAPSHOT_SUITES = {f"Regressions / Regression suite ({r})": ("completed", "success")
                   for r in agent.closure_evidence.PLATFORMS.values()}


def test_snapshot_run_accepts_running_qualification_once_suites_finished(monkeypatch):
    sha, url = "a" * 40, f"https://github.com/{agent.REPO}/actions/runs/77"
    red = dict(SNAPSHOT_SUITES, **{"Regressions / Regression suite (macos-15)": ("completed", "failure"),
                                   agent.QUALIFY_PROMOTE_JOB: ("in_progress", None)})
    for states in (SNAPSHOT_SUITES, red):
        monkeypatch.setattr(agent, "gh", _snapshot_gh(sha, states))
        assert agent.snapshot_run(sha, 77) == url
    for incomplete in ({"Regressions / Regression suite (windows-2025)": ("completed", "cancelled")},
                       {"Regressions / Regression suite (windows-2025)": ("completed", "skipped")}):
        monkeypatch.setattr(agent, "gh", _snapshot_gh(sha, dict(SNAPSHOT_SUITES, **incomplete)))
        assert agent.snapshot_run(sha, 77) == url
    running = dict(SNAPSHOT_SUITES, **{"Regressions / Regression suite (ubuntu-24.04)": ("in_progress", None)})
    monkeypatch.setattr(agent, "gh", _snapshot_gh(sha, running))
    assert agent.snapshot_run(sha, 77) is None
    missing = {k: v for k, v in SNAPSHOT_SUITES.items() if "windows" not in k}
    monkeypatch.setattr(agent, "gh", _snapshot_gh(sha, missing))
    assert agent.snapshot_run(sha, 77) == url
    monkeypatch.setattr(agent, "gh", _snapshot_gh(sha, {k: ("completed", "cancelled") for k in SNAPSHOT_SUITES}))
    assert agent.snapshot_run(sha, 77) is None
    base = {"id": 77, "head_sha": sha, "head_branch": "develop", "event": "push",
            "path": ".github/workflows/qualify-test.yml"}
    for change in ({"head_sha": "b" * 40}, {"head_branch": "test"}, {"event": "pull_request"},
                   {"path": ".github/workflows/verify.yml"}, {"id": 78}):
        monkeypatch.setattr(agent, "gh", _snapshot_gh(sha, SNAPSHOT_SUITES, run=dict(base, **change)))
        assert agent.snapshot_run(sha, 77) is None
    assert agent.snapshot_run(sha, 0) is None


def test_snapshot_closure_closes_on_own_tests_and_honours_holds(monkeypatch, capsys):
    """A red snapshot still closes a ticket whose named tests passed everywhere; held ones wait."""
    tested, source = "c" * 40, "a" * 40
    ready = (source, "Required tests: tests/test_core.py")
    calls = _sweep(monkeypatch, head="d" * 40, promoted=tested, ready_for={584: ready, 600: ready})
    url = f"https://github.com/{agent.REPO}/actions/runs/91"
    monkeypatch.setattr(agent, "snapshot_run", lambda s, rid: url if (s, rid) == (tested, 91) else None)
    monkeypatch.setattr(agent, "regression_run", lambda s: None)
    monkeypatch.setattr(agent, "qualification_run", lambda s: None)
    args = agent.build_parser().parse_args(["reconcile", "584", "600", "--close-tested", "--tested-sha", tested,
                                            "--run-id", "91", "--hold", "600"])
    assert agent.cmd_reconcile(args) == 0
    out = capsys.readouterr().out
    assert ("reports", tested, 91) in calls and ("close", 584) in calls
    assert ("close", 600) not in calls and "#600: HOLD" in out
    records = [c[1] for c in calls if c[0] == "receipt-body"]
    assert len(records) == 1
    receipt = agent.selective_receipt.read({"author_association": "OWNER", "body": records[0]})
    assert receipt["issue"] == 584 and receipt["snapshot"] == tested and receipt["run_id"] == 91
    assert receipt["source"] == source and receipt["acceptance"] == "f" * 64
    assert receipt["attempt"] == 2


def test_snapshot_closure_refuses_without_scoping_or_identity(monkeypatch, capsys):
    tested = "c" * 40
    calls = _sweep(monkeypatch, head="d" * 40, promoted=tested,
                   ready_for={584: ("a" * 40, "Required tests: tests/test_core.py")})
    monkeypatch.setattr(agent, "snapshot_run", lambda s, rid: None)
    parse = agent.build_parser().parse_args
    assert agent.cmd_reconcile(parse(["reconcile", "584", "--close-tested", "--tested-sha", tested,
                                      "--run-id", "91", "--hold", "all"])) == 0
    assert agent.cmd_reconcile(parse(["reconcile", "584", "--close-tested", "--tested-sha", tested,
                                      "--run-id", "91"])) == 0
    assert agent.cmd_reconcile(parse(["reconcile", "584", "--close-tested", "--run-id", "91"])) == 2
    assert agent.cmd_reconcile(parse(["reconcile", "584", "--close-tested", "--tested-sha", tested,
                                      "--run-id", "91", "--hold", "x"])) == 2
    assert not any(c[0] == "close" for c in calls)
    assert "#584: WAIT" in capsys.readouterr().out


def test_unrun_ship_pytest_files_are_deferred_and_still_reported_unverified(monkeypatch, tmp_path, capsys):
    """#3539: a permit wait leaves owed work in the ledger, never a pass; a real failure still blocks."""
    remote, _first, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    integrate = github_pr(monkeypatch, worker, remote)
    deferred = []
    monkeypatch.setattr(agent.ship_impact, "defer_unverified",
                        lambda files, changed, issue=None: deferred.append((files, issue)) or "0123456789ab")
    def plan(changed, tests, extra=(), skip=()):
        assert not skip
        return [("pytest (2 files)", ["pytest", "tests/test_a.py", "tests/test_b.py"])]

    monkeypatch.setattr(agent, "plan_checks", plan)
    outcome = {"res": None}
    monkeypatch.setattr(agent, "run_headless_check", lambda cmd, timeout=180: (
        outcome["res"], "" if outcome["res"] else "shared process budget unavailable"))
    args = agent.build_parser().parse_args(["ship", "--next", "none"])
    commit(worker, "feature.txt", "waits for a permit\n")
    base = run(remote, "rev-parse", "develop")
    assert agent.cmd_ship(args) == 7
    assert run(remote, "rev-parse", "develop") == base
    assert "UNVERIFIED" in task["pending_pr"]["verification"]
    integrate()
    assert agent.cmd_ship(args) == 0
    out = capsys.readouterr().out
    assert ("pytest (2 files): UNVERIFIED (shared process budget unavailable); "
            "deferred to batch_certify (ledger id 0123456789ab)") in out
    assert deferred == [(["tests/test_a.py", "tests/test_b.py"], task["issue"])]

    outcome["res"] = subprocess.CompletedProcess(["pytest"], 1, stdout="FAILED tests/test_a.py::t\n", stderr="")
    monkeypatch.setattr(agent, "attribute_failures", lambda ids, out: {
        i: {"verdict": "new", "reason": "passes at base"} for i in ids})
    commit(worker, "more.txt", "now it ran and failed\n")
    assert agent.cmd_ship(args) == 1  # a file that ran and failed still blocks
    assert len(deferred) == 1


@pytest.mark.parametrize("freshness", ["current", "stale", "unknown"])
def test_legacy_pending_shipment_preserves_receipt_without_merge(monkeypatch, freshness):
    task = {"issue": 584, "pending_pr": {"sha": "a" * 40}}
    before = dict(task)
    monkeypatch.setattr(agent, "pending_pr_freshness", lambda t: freshness)
    monkeypatch.setattr(agent, "recover_pending_pr", lambda t: pytest.fail("legacy merge"))
    monkeypatch.setattr(agent, "persist_private_task", lambda t: pytest.fail("receipt overwritten"))
    assert agent.resume_pending_shipment(task) == 7
    assert task == before


def test_classic_merge_entry_point_is_permanently_refused(monkeypatch):
    monkeypatch.setattr(agent, "gh_cli", lambda *args: pytest.fail("independent GitHub mutation"))
    merged, message = agent.complete_ticket_pr({"issue": 584}, "a" * 40, "unverified")
    assert not merged
    assert "retired" in message


def test_snapshot_closure_skips_blocked_queue_head_and_reuses_run_evidence(monkeypatch, capsys):
    tested, source = "c" * 40, "a" * 40
    held = list(range(1, 36))
    stale = list(range(36, 46))
    ready = {n: (source, "Required tests: tests/test_core.py") for n in (46, 47, 48)}
    calls = _sweep(monkeypatch, head="d" * 40, promoted=tested, ready_for=ready)
    url = f"https://github.com/{agent.REPO}/actions/runs/91"
    monkeypatch.setattr(agent, "snapshot_run", lambda s, rid: url)
    walked = []
    monkeypatch.setattr(agent, "latest_ticket_commits",
                        lambda numbers, sha: walked.append(numbers) or {})
    args = agent.build_parser().parse_args(
        ["reconcile", *map(str, held + stale + list(ready)),
         "--close-tested", "--tested-sha", tested, "--run-id", "91",
         "--hold", ",".join(map(str, held)), "--limit", "2"])
    assert agent.cmd_reconcile(args) == 0
    assert [c for c in calls if c[0] == "close"] == [("close", 46), ("close", 47)]
    assert calls.count(("reports", tested, 91)) == 1
    assert walked == [stale + list(ready)]
    assert "scanned 47/48 candidates; closed 2/2" in capsys.readouterr().out


def test_snapshot_closure_scan_is_bounded_when_no_candidate_is_ready(monkeypatch, capsys):
    tested = "c" * 40
    calls = _sweep(monkeypatch, head="d" * 40, promoted=tested, ready_for={})
    url = f"https://github.com/{agent.REPO}/actions/runs/91"
    monkeypatch.setattr(agent, "snapshot_run", lambda s, rid: url)
    inspected = []
    monkeypatch.setattr(agent, "_closure_ready",
                        lambda n, *a, **kw: inspected.append(n) or None)
    args = agent.build_parser().parse_args(
        ["reconcile", *map(str, range(1, 321)), "--close-tested",
         "--tested-sha", tested, "--run-id", "91", "--limit", "30"])
    assert agent.cmd_reconcile(args) == 0
    assert inspected == list(range(1, 301))
    assert not any(c[0] in ("reports", "close") for c in calls)
    assert "scanned 300/320 candidates; closed 0/30" in capsys.readouterr().out


def test_snapshot_deferred_queue_pages_and_recovers_unlabelled_receipts(monkeypatch):
    pages = []
    def get(endpoint):
        pages.append(endpoint)
        if "page=2" in endpoint:
            return [{"number": 100}, {"number": 101}, {"number": 102, "pull_request": {}}]
        return [{"number": n} for n in range(1, 101)]
    monkeypatch.setattr(agent, "gh", get)
    monkeypatch.setattr(agent, "recent_comments", lambda: [
        {"author_association": "OWNER", "body":
         "<!-- sc-await-tests v1 issue=103 sha=" + "a" * 40 + " acceptance=" + "b" * 64 + " -->"}])
    assert agent.deferred_queue(snapshot=True) == list(range(1, 102)) + [103]
    assert len(pages) == 2


def test_snapshot_closure_can_drain_more_than_thirty_receipts(monkeypatch, capsys):
    tested, source = "c" * 40, "a" * 40
    ready = {n: (source, "Required tests: tests/test_core.py") for n in range(1, 49)}
    calls = _sweep(monkeypatch, head="d" * 40, promoted=tested, ready_for=ready)
    monkeypatch.setattr(agent, "snapshot_run", lambda s, rid: f"https://github.com/{agent.REPO}/actions/runs/91")
    args = agent.build_parser().parse_args(
        ["reconcile", *map(str, ready), "--close-tested", "--tested-sha", tested,
         "--run-id", "91", "--limit", "100"])
    assert agent.cmd_reconcile(args) == 0
    assert [c[1] for c in calls if c[0] == "close"] == list(ready)
    assert calls.count(("reports", tested, 91)) == 1
    assert "closed 48/100" in capsys.readouterr().out


def test_snapshot_closure_does_not_close_after_attempt_changes(monkeypatch, capsys):
    tested = "c" * 40
    calls = _sweep(monkeypatch, head="d" * 40, promoted=tested,
                   ready_for={584: ("a" * 40, "Required tests: tests/test_core.py")})
    monkeypatch.setattr(agent, "snapshot_run", lambda s, rid:
                        f"https://github.com/{agent.REPO}/actions/runs/91")
    monkeypatch.setattr(agent, "snapshot_attempt_matches", lambda *a: False)
    args = agent.build_parser().parse_args(["reconcile", "584", "--close-tested",
                                            "--tested-sha", tested, "--run-id", "91"])
    assert agent.cmd_reconcile(args) == 0
    assert ("claim", 584) in calls and ("release", 584) in calls
    assert not any(c[0] in ("record", "close") for c in calls)
    assert "closure evidence changed" in capsys.readouterr().out


# -- #5669: by default ship leaves suites to central certification --------------------------
def _ship_rig(monkeypatch, tmp_path, guards):
    monkeypatch.delenv("SC_SHIP_LOCAL_TESTS", raising=False)   # the central default, not this file's opt-in
    remote, _first, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    monkeypatch.setattr(agent, "STATIC_GUARDS", tuple(guards))
    for guard in guards:
        commit(worker, guard, "def test_guard():\n    assert True\n")
    commit(worker, "tests/test_feature.py", "import feature\n\ndef test_it():\n    assert True\n")
    run(worker, "push", "-q", "origin", "develop")
    assert run(worker, "rev-parse", "HEAD") == run(worker, "rev-parse", "origin/develop")
    task = ticket(worker)
    assert run(worker, "diff", "--name-only", "origin/develop...HEAD") == ""
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda task, *_a, **_k: True)
    monkeypatch.setattr(agent, "persist_private_task", lambda task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *args: True)
    integrate = github_pr(monkeypatch, worker, remote)
    deferred, ran = [], []
    monkeypatch.setattr(agent.ship_impact, "defer_unverified",
                        lambda files, changed, issue=None: deferred.append((list(files), issue)) or "0123456789ab")
    monkeypatch.setattr(agent.ship_impact, "extra_tests", lambda changed, chosen: ([], ""))
    monkeypatch.setattr(agent.ship_impact, "reuse", lambda selected: ([], list(selected), ""))
    monkeypatch.setattr(agent.ship_impact, "record_passes", lambda files: 0)
    monkeypatch.setattr(agent, "tests_for", lambda changed, tests: ["tests/test_feature.py"])
    monkeypatch.setattr(agent, "mypy_gated", lambda: set())   # the fixture repository has no pyproject.toml
    outcome = {"code": 0, "out": ""}

    def check(cmd, timeout=180):
        ran.append(list(cmd))
        return subprocess.CompletedProcess(cmd, outcome["code"], stdout=outcome["out"], stderr=""), ""

    monkeypatch.setattr(agent, "run_headless_check", check)
    queue_pr(monkeypatch, remote, task)
    return worker, task, integrate, deferred, ran, outcome


def test_ship_runs_guards_only_and_reports_the_suites_as_owed(monkeypatch, tmp_path, capsys):
    guards = ["tests/test_guard_a.py", "tests/test_guard_b.py"]
    worker, task, integrate, deferred, ran, _outcome = _ship_rig(monkeypatch, tmp_path, guards)
    args = agent.build_parser().parse_args(["ship", "--next", "none"])
    commit(worker, "feature.py", "VALUE = 1\n")
    assert agent.cmd_ship(args) == 7      # queued for the coordinator, as every shipment is
    out = capsys.readouterr().out
    assert deferred == [(["tests/test_feature.py"], task["issue"])]
    assert "1 file(s) left to central certification (ledger id 0123456789ab); not run here" in out
    suites = [cmd for cmd in ran if "pytest" in cmd]      # compile and ruff also name changed files
    tested = [arg for cmd in suites for arg in cmd if arg.startswith("tests/")]
    assert sorted(set(tested)) == guards, "only the static guards ran locally"
    verification = task["pending_pr"]["verification"]
    assert "pytest (1 files) (UNVERIFIED; central certification, ledger id 0123456789ab)" in verification


def test_ship_runs_author_edited_test_and_defers_other_impact(monkeypatch, tmp_path):
    guards = ["tests/test_guard_a.py"]
    worker, task, _integrate, deferred, ran, _outcome = _ship_rig(monkeypatch, tmp_path, guards)
    monkeypatch.setattr(agent, "tests_for",
                        lambda changed, tests: ["tests/test_feature.py", "tests/test_author.py"])
    commit(worker, "tests/test_author.py", "def test_author():\n    assert True\n")
    assert agent.cmd_ship(agent.build_parser().parse_args(["ship", "--next", "none"])) == 7
    assert deferred == [(["tests/test_feature.py"], task["issue"])]
    tested = {arg for cmd in ran if "pytest" in cmd for arg in cmd if arg.startswith("tests/")}
    assert tested == set(guards) | {"tests/test_author.py"}


def test_central_split_keeps_author_tests_even_without_static_guards(tmp_path):
    own = ("tests/test_author.py",)
    selected = ["tests/test_author.py", "tests/test_importer.py"]
    assert agent.central_split(selected, local=False, root=tmp_path, own=own) == (
        list(own), ["tests/test_importer.py"])


def test_ship_refuses_publication_when_central_debt_cannot_be_recorded(monkeypatch, tmp_path):
    worker, _task, _integrate, _deferred, ran, _ = _ship_rig(monkeypatch, tmp_path, [])
    commit(worker, "tests/test_author.py", "def test_author():\n    assert True\n")
    monkeypatch.setattr(agent.ship_impact, "defer_unverified", lambda *a, **k: None)
    args = agent.build_parser().parse_args(["ship", "--next", "none"])
    assert agent.cmd_ship(args) == 1
    assert not ran


def test_a_newly_red_guard_still_blocks_the_ship(monkeypatch, tmp_path):
    guards = ["tests/test_guard_a.py"]
    worker, _task, _integrate, _deferred, _ran, outcome = _ship_rig(monkeypatch, tmp_path, guards)
    outcome.update(code=1, out="FAILED tests/test_guard_a.py::test_guard\n")
    monkeypatch.setattr(agent, "attribute_failures", lambda ids, out: {
        i: {"verdict": "new", "reason": "passes at base"} for i in ids})
    args = agent.build_parser().parse_args(["ship", "--next", "none"])
    commit(worker, "feature.py", "VALUE = 2\n")
    assert agent.cmd_ship(args) == 1


def test_opting_in_runs_the_selected_suites_locally_as_before(monkeypatch, tmp_path, capsys):
    guards = ["tests/test_guard_a.py"]
    worker, task, _integrate, deferred, ran, _outcome = _ship_rig(monkeypatch, tmp_path, guards)
    monkeypatch.setenv("SC_SHIP_LOCAL_TESTS", "1")
    args = agent.build_parser().parse_args(["ship", "--next", "none"])
    commit(worker, "feature.py", "VALUE = 3\n")
    assert agent.cmd_ship(args) == 7
    assert deferred == []
    assert any("pytest" in cmd and "tests/test_feature.py" in cmd for cmd in ran)
    assert "central certification" not in capsys.readouterr().out
    assert "central certification" not in task["pending_pr"]["verification"]


def test_repo_relative_test_keys_use_forward_slashes_even_for_windows_paths():
    from pathlib import PureWindowsPath
    key = agent._repo_rel(PureWindowsPath("C:/repo/tests/test_author.py"), PureWindowsPath("C:/repo"))
    assert key == "tests/test_author.py"       # git reports changed files this way; a backslash key never matches


def test_batched_ship_receipts_keep_only_proven_files(monkeypatch):
    files = [f"tests/test_{letter}.py" for letter in "abcd"]

    def check(cmd, timeout, run):
        result = subprocess.CompletedProcess(cmd, 0, "", "")
        result.sc_positive_files = [cmd[-1]] if cmd[-1] in files[:2] else []
        return result, ""

    monkeypatch.setattr(agent.ship_impact, "receipted_check", check)
    result, reason = agent.run_headless_check([sys.executable, "-m", "pytest", "-q", "-x", *files])
    assert result.returncode == 0 and reason == ""
    assert agent.ship_impact.positive_files(result, files) == files[:2]
