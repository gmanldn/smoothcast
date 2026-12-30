"""#3426: a queued receipt follows its owner's rebased head, and only that.

After a serial-queue merge conflict the owner rebases its own ticket branch.
`ship` must re-point the private receipt at the new head and re-hand the PR,
but fail closed (exit 7, receipt untouched) for anything that is not the
ticket's own, source-only head. Offline: temporary repos, faked `gh`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from test_agent_lifecycle import agent, commit, run, seed_git, ticket
import integration_queue


@pytest.fixture(autouse=True)
def _offline_private_clone(monkeypatch, tmp_path):
    monkeypatch.setenv("SC_WORKTREE_POOL", str(tmp_path / "worktrees"))
    monkeypatch.setattr(agent, "primary_checkout_refusal", lambda: "")
    monkeypatch.setattr(agent, "sync_owner_quietly", lambda: None)


def queued(monkeypatch, tmp_path):
    """A worker whose PR #9 was queued at `old`, then rebased and force-pushed to `new`."""
    remote, coordinator, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    branch = task["branch"]
    commit(worker, "feature.txt", "first\n")
    old = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{branch}")
    task["pending_pr"] = {"queued": True, "sha": old, "remote_sha": "", "pr": 9,
                          "files": ["feature.txt"], "verification": "not run (unverified)"}
    # develop moves on; the owner rebases and pushes its own branch with lease.
    commit(coordinator, "incoming.txt", "develop\n")
    run(coordinator, "push", "-q", "origin", "develop")
    run(worker, "fetch", "-q", "origin", "develop")
    run(worker, "rebase", "-q", "origin/develop")
    new = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", f"--force-with-lease=refs/heads/{branch}:{old}", "origin", f"HEAD:{branch}")
    state = {"number": 9, "headRefName": branch, "headRefOid": new, "baseRefName": "develop",
             "isCrossRepository": False, "isDraft": False, "state": "OPEN",
             "labels": [{"name": agent.QUEUE_LABEL}], "autoMergeRequest": None}
    edits = []

    def fake(*args):
        if args[:2] == ("pr", "view"):
            return subprocess.CompletedProcess(args, 0, json.dumps(state), "")
        if args[:2] == ("pr", "edit"):
            edits.append(args)
            state["labels"] = [{"name": agent.QUEUE_LABEL}]
            return subprocess.CompletedProcess(args, 0, "", "")
        pytest.fail(f"unexpected GH call: {args}")

    monkeypatch.setattr(agent, "gh_cli", fake)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "persist_private_task", lambda t: True)
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda t, *a, **k: True)
    monkeypatch.setattr(agent, "complete_ticket_pr", lambda *a: pytest.fail("independent merge"))
    return task, state, edits, worker, old, new


def queued_fast_forward(monkeypatch, tmp_path):
    """A queue worker whose original receipt remains an ancestor of an owner merge."""
    _remote, coordinator, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    branch = task["branch"]
    commit(worker, "feature.txt", "first\n")
    old = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{branch}")
    task["pending_pr"] = {"queued": True, "sha": old, "remote_sha": "", "pr": 9,
                          "files": ["feature.txt"], "verification": "compile, ruff"}
    commit(coordinator, "incoming.txt", "develop\n")
    run(coordinator, "push", "-q", "origin", "develop")
    run(worker, "fetch", "-q", "origin", "develop")
    run(worker, "merge", "--no-ff", "-m", agent.INTEGRATION_MERGE,
        "origin/develop")
    new = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{branch}")
    row = {"number": 9, "headRefName": branch, "headRefOid": new,
           "baseRefName": "develop", "isCrossRepository": False, "isDraft": False,
           "state": "OPEN", "labels": [{"name": agent.QUEUE_LABEL}],
           "autoMergeRequest": None}
    monkeypatch.setattr(agent, "queue_json", lambda *args: row)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "persist_private_task", lambda _task: True)
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *_a, **_k: True)
    return task, worker, old, new, row


def add_coordinator_patch(worker: Path, branch: str) -> str:
    """Append the serial coordinator's one-file PATCH after its develop merge."""
    version = worker / "src/version.py"
    version.write_text(version.read_text(encoding="utf-8").replace(
        "PATCH = 51", "PATCH = 52"), encoding="utf-8")
    run(worker, "add", "src/version.py")
    run(worker, "commit", "-qm", f"chore(version): advance shipment PATCH {agent.ship_patch.MARKER}")
    patch = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{branch}")
    return patch


def queued_coordinator_patch(monkeypatch, tmp_path):
    """A source-only PR advanced by the serial coordinator's exact merge + PATCH tail."""
    remote, coordinator, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    task = ticket(worker)
    branch = task["branch"]
    commit(worker, "feature.txt", "source\n")
    source = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{branch}")
    task["pending_pr"] = {"queued": True, "sha": source, "remote_sha": "", "pr": 9,
                          "files": ["feature.txt"], "verification": "compile, ruff"}

    commit(coordinator, "incoming.txt", "develop\n")
    run(coordinator, "push", "-q", "origin", "develop")
    run(coordinator, "fetch", "-q", "origin", branch)
    run(coordinator, "merge", "--no-ff", "-m", agent.INTEGRATION_MERGE, f"origin/{branch}")
    patch = add_coordinator_patch(coordinator, branch)
    run(worker, "fetch", "-q", "origin", branch)
    run(worker, "merge", "--ff-only", "FETCH_HEAD")

    row = {"number": 9, "headRefName": branch, "headRefOid": patch,
           "baseRefName": "develop", "isCrossRepository": False, "isDraft": False,
           "state": "OPEN", "labels": [{"name": agent.QUEUE_LABEL}],
           "autoMergeRequest": None}
    monkeypatch.setattr(agent, "queue_json", lambda *args: row)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "persist_private_task", lambda _task: True)
    monkeypatch.setattr(agent, "ensure_live_task_claim", lambda *_a, **_k: True)
    return remote, coordinator, worker, task, source, patch, row


def ship():
    return agent.cmd_ship(agent.build_parser().parse_args(["ship"]))


def test_rebased_own_head_repoints_receipt_and_rehands(monkeypatch, tmp_path, capsys):
    task, state, edits, _worker, old, new = queued(monkeypatch, tmp_path)
    assert old != new
    assert ship() == 7  # handed to serial integration again
    out = capsys.readouterr().out
    assert "re-pointed" in out and "handed to serial integration" in out
    assert task["pending_pr"]["sha"] == task["pending_pr"]["remote_sha"] == new
    assert task["pending_pr"]["pr"] == 9 and task["pending_pr"]["queued"] is True
    # Label lost on conflict: the re-handed exact head gets it back.
    state["labels"] = []
    assert ship() == 7 and len(edits) == 1


def test_stale_receipt_fast_forwards_only_to_exact_open_pr_and_remote_head(
        monkeypatch, tmp_path, capsys):
    task, worker, old, new, _row = queued_fast_forward(monkeypatch, tmp_path)
    assert old != new
    assert run(worker, "merge-base", "--is-ancestor", old, new) == ""

    assert agent.resume_queued_shipment(task) == 7

    out = capsys.readouterr().out
    assert "re-pointed" in out and "handed to serial integration" in out
    assert run(worker, "rev-parse", "HEAD") == new
    assert task["pending_pr"]["sha"] == task["pending_pr"]["remote_sha"] == new
    assert task["pending_pr"]["pr"] == 9


def test_open_pr_coordinator_patch_tail_keeps_original_source_receipt(monkeypatch, tmp_path, capsys):
    _remote, _coordinator, worker, task, source, patch, _row = queued_coordinator_patch(
        monkeypatch, tmp_path)

    assert agent.ship_patch.is_generated_head(worker)
    assert agent.coordinator_tail(source, patch)
    assert agent.resume_queued_shipment(task) == 7

    out = capsys.readouterr().out
    assert "handed to serial integration" in out
    assert task["pending_pr"]["sha"] == source
    assert run(worker, "rev-parse", "HEAD") == patch


def test_merged_pr_coordinator_patch_tail_reconciles_exact_merge(monkeypatch, tmp_path, capsys):
    remote, _coordinator, worker, task, source, patch, row = queued_coordinator_patch(
        monkeypatch, tmp_path)
    branch = task["branch"]

    allocator = tmp_path / "merge-coordinator"
    subprocess.run(["git", "clone", "-q", "-b", "develop", str(remote), str(allocator)], check=True)
    run(allocator, "config", "user.email", "merge@example.invalid")
    run(allocator, "config", "user.name", "SmoothCast Coordinator")
    run(allocator, "fetch", "-q", "origin", branch)
    run(allocator, "merge", "--no-ff", "-m", "Merge queued ticket", f"origin/{branch}")
    merge = run(allocator, "rev-parse", "HEAD")
    run(allocator, "push", "-q", "origin", "develop")

    row.update(state="MERGED", mergeCommit={"oid": merge})
    monkeypatch.setattr(agent, "queue_json", lambda *args: row)
    monkeypatch.setattr(agent, "private_task", lambda: task)
    monkeypatch.setattr(agent, "persist_private_task", lambda _task: True)
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *_args: True)

    assert agent.ship_patch.is_generated_head(worker)
    assert agent.coordinator_tail(source, patch)
    assert agent.resume_queued_shipment(task) == 0

    out = capsys.readouterr().out
    assert "integrated at" in out
    assert "pending_pr" not in task
    assert run(worker, "rev-parse", "HEAD") == merge


def test_stale_receipt_refuses_non_fast_forward_remote_pr_head(monkeypatch, tmp_path, capsys):
    task, state, _edits, worker, old, new = queued(monkeypatch, tmp_path)
    run(worker, "reset", "--hard", old)
    receipt = dict(task["pending_pr"])

    assert agent.resume_queued_shipment(task) == 7

    out = capsys.readouterr().out
    assert "manual recovery required" in out
    assert task["pending_pr"] == receipt
    assert run(worker, "rev-parse", "HEAD") == old
    assert state["headRefOid"] == new


def refused(task, old, capsys):
    assert ship() == 7
    assert "preserving receipt" in capsys.readouterr().out
    assert task["pending_pr"]["sha"] == old


def test_refuses_when_pr_head_differs_from_local_head(monkeypatch, tmp_path, capsys):
    task, state, _e, _w, old, _new = queued(monkeypatch, tmp_path)
    state["headRefOid"] = "f" * 40
    refused(task, old, capsys)


def test_refuses_when_remote_branch_is_not_local_head(monkeypatch, tmp_path, capsys):
    task, _s, _e, worker, old, _new = queued(monkeypatch, tmp_path)
    commit(worker, "unpushed.txt", "local only\n")
    refused(task, old, capsys)


@pytest.mark.parametrize("field,value", [("state", "CLOSED"), ("baseRefName", "main"),
                                         ("isCrossRepository", True), ("isDraft", True),
                                         ("headRefName", "sc/issue-584-someoneelse")])
def test_refuses_a_pr_that_is_not_this_tickets_open_queue_pr(monkeypatch, tmp_path, capsys, field, value):
    task, state, _e, _w, old, _new = queued(monkeypatch, tmp_path)
    state[field] = value
    refused(task, old, capsys)


@pytest.mark.parametrize("path", ["src/version.py", "CHANGELOG.md"])
def test_refuses_a_rebased_head_that_edits_release_metadata(monkeypatch, tmp_path, capsys, path):
    task, state, _e, worker, old, _new = queued(monkeypatch, tmp_path)
    commit(worker, path, "PATCH = 99\n")
    head = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "-f", "origin", f"HEAD:{task['branch']}")
    state["headRefOid"] = head
    refused(task, old, capsys)


def test_refuses_a_generated_patch_head(monkeypatch, tmp_path, capsys):
    task, state, _e, worker, old, _new = queued(monkeypatch, tmp_path)
    monkeypatch.setattr(agent.ship_patch, "is_generated_head", lambda root: True)
    refused(task, old, capsys)


def test_refuses_without_a_recorded_pr_number(monkeypatch, tmp_path, capsys):
    task, _s, _e, _w, old, _new = queued(monkeypatch, tmp_path)
    task["pending_pr"]["pr"] = None
    refused(task, old, capsys)


def test_refuses_a_dirty_worktree(monkeypatch, tmp_path, capsys):
    task, _s, _e, worker, old, _new = queued(monkeypatch, tmp_path)
    (worker / "feature.txt").write_text("uncommitted\n")
    refused(task, old, capsys)


# --- #8842: no force-push recoveries; only our own fast-forward or the coordinator's commits ---

def follow_up(monkeypatch, tmp_path):
    """PR #9 is queued at `source`; the remote branch still holds exactly that."""
    remote, coordinator, worker, task, source, _patch, row = queued_coordinator_patch(
        monkeypatch, tmp_path)
    branch = task["branch"]
    run(worker, "reset", "-q", "--hard", source)
    run(coordinator, "push", "-q", "-f", "origin", f"{source}:refs/heads/{branch}")
    run(coordinator, "reset", "-q", "--hard", "origin/develop")  # drop the fixture's local candidate
    row["headRefOid"] = source
    monkeypatch.setattr(agent, "gh", lambda *args: {"state": "open"})
    for lease_step in ("ensure_task_scope", "wait_for_ship_leases", "begin_ship_lease"):
        monkeypatch.setattr(agent, lease_step, lambda *_a, **_k: True)
    return remote, coordinator, worker, task, source, row


def ship_unchecked():
    return agent.cmd_ship(agent.build_parser().parse_args(["ship", "--skip-checks"]))


def test_develop_merge_and_fix_ship_again_by_plain_push(monkeypatch, tmp_path, capsys):
    remote, _c, worker, task, source, _row = follow_up(monkeypatch, tmp_path)
    run(worker, "fetch", "-q", "origin", "develop")
    run(worker, "merge", "-q", "--no-ff", "-m", "Merge origin/develop into ticket", "origin/develop")
    commit(worker, "fix.txt", "resolved\n")
    head = run(worker, "rev-parse", "HEAD")

    assert ship_unchecked() == 7

    assert "handed to serial integration" in capsys.readouterr().out
    assert run(remote, "rev-parse", task["branch"]) == head != source
    assert task["pending_pr"]["sha"] == head and task["pending_pr"]["pr"] == 9


def test_unknown_remote_commit_is_never_overwritten(monkeypatch, tmp_path, capsys):
    remote, coordinator, worker, task, source, row = follow_up(monkeypatch, tmp_path)
    run(coordinator, "checkout", "-q", "-B", "other", source)
    commit(coordinator, "theirs.txt", "someone else\n")
    theirs = run(coordinator, "rev-parse", "HEAD")
    run(coordinator, "push", "-q", "origin", f"HEAD:{task['branch']}")
    row["headRefOid"] = theirs
    commit(worker, "fix.txt", "mine\n")
    receipt = dict(task["pending_pr"])

    assert ship_unchecked() == 7

    assert "agent.py recover 584" in capsys.readouterr().out
    assert run(remote, "rev-parse", task["branch"]) == theirs
    assert task["pending_pr"] == receipt


def coordinator_candidate(coordinator, worker, task, merges: int) -> str:
    """The coordinator merges develop *merges* times onto the source, then allocates PATCH."""
    branch = task["branch"]
    run(coordinator, "fetch", "-q", "origin", branch)
    run(coordinator, "checkout", "-q", "-B", "cand", f"origin/{branch}")
    for n in range(merges):
        run(coordinator, "checkout", "-q", "develop")
        commit(coordinator, f"later{n}.txt", "unrelated\n")
        run(coordinator, "push", "-q", "origin", "develop")
        run(coordinator, "checkout", "-q", "cand")
        run(coordinator, "merge", "-q", "--no-ff", "-m", agent.INTEGRATION_MERGE, "develop")
    return allocate(coordinator, branch)


def allocate(coordinator, branch: str, *push_args: str) -> str:
    """The coordinator's real PATCH commit: exact shipment_source content."""
    parent = run(coordinator, "rev-parse", "HEAD")
    version = coordinator / "src/version.py"
    version.write_text(agent.ship_patch.shipment_source(version.read_text(), parent))
    run(coordinator, "commit", "-qam",
        f"chore(version): advance shipment PATCH {agent.ship_patch.MARKER}")
    run(coordinator, "push", "-q", *push_args, "origin", f"HEAD:{branch}")
    return run(coordinator, "rev-parse", "HEAD")


@pytest.mark.parametrize("already_adopted", [False, True])
def test_open_candidate_after_several_develop_merges_keeps_the_receipt(
        monkeypatch, tmp_path, capsys, already_adopted):
    _r, coordinator, worker, task, source, row = follow_up(monkeypatch, tmp_path)
    tip = row["headRefOid"] = coordinator_candidate(coordinator, worker, task, 3)
    if already_adopted:  # the state the old code left behind, refused forever
        run(worker, "fetch", "-q", "origin", task["branch"])
        run(worker, "merge", "-q", "--ff-only", tip)

    assert ship_unchecked() == 7

    assert "handed to serial integration" in capsys.readouterr().out
    assert task["pending_pr"]["sha"] == source
    assert run(worker, "rev-parse", "HEAD") == (tip if already_adopted else source)


def test_conflict_on_a_candidate_is_repaired_by_recover_merge_and_ship(monkeypatch, tmp_path, capsys):
    """The integration comment's steps: the published PATCH commit stays, nothing is forced."""
    remote, coordinator, worker, task, _source, row = follow_up(monkeypatch, tmp_path)
    tip = row["headRefOid"] = coordinator_candidate(coordinator, worker, task, 1)
    run(coordinator, "checkout", "-q", "develop")
    commit(coordinator, "src/version.py", "MAJOR = 1\nMINOR = 2\nPATCH = 53\n")
    run(coordinator, "push", "-q", "origin", "develop")

    assert agent.cmd_recover(agent.build_parser().parse_args(["recover", "584"])) == 0
    run(worker, "fetch", "-q", "origin", "develop")
    merged = subprocess.run(["git", "-C", str(worker), "merge", "--no-commit", "--no-ff",
                             "origin/develop"], capture_output=True)
    assert merged.returncode  # version.py conflicts: keep develop's
    run(worker, "checkout", "origin/develop", "--", "src/version.py")
    run(worker, "commit", "-qm", "Merge origin/develop")
    head = run(worker, "rev-parse", "HEAD")
    capsys.readouterr()

    assert ship_unchecked() == 7

    assert "handed to serial integration" in capsys.readouterr().out
    assert run(remote, "rev-parse", task["branch"]) == head != tip
    assert task["pending_pr"]["sha"] == head
    if os.name == "nt":
        return  # the coordinator runs on Linux only; a Windows text pipe changes the version blob it hashes
    # The coordinator's own preparation and identity validation accept that head.
    run(coordinator, "fetch", "-q", "origin", "develop", task["branch"])
    monkeypatch.chdir(coordinator)
    candidate = integration_queue.prepare(run(coordinator, "rev-parse", "origin/develop"),
                                          head, task["branch"])
    assert run(coordinator, "rev-parse", f"{candidate}^") == head


def test_fix_on_a_candidate_waits_for_develop_to_pass_its_patch(monkeypatch, tmp_path, capsys):
    remote, coordinator, worker, task, _source, row = follow_up(monkeypatch, tmp_path)
    tip = row["headRefOid"] = coordinator_candidate(coordinator, worker, task, 1)
    run(worker, "fetch", "-q", "origin", task["branch"])
    run(worker, "merge", "-q", "--ff-only", tip)
    commit(worker, "fix.txt", "red check on the candidate\n")

    assert ship_unchecked() == 6

    assert "coordinator's unlanded PATCH" in capsys.readouterr().out
    assert run(remote, "rev-parse", task["branch"]) == tip


@pytest.mark.parametrize("merged", [False, True])
def test_superseded_candidate_in_the_worktree_is_dropped_not_refused(
        monkeypatch, tmp_path, capsys, merged):
    """#8863: the worker adopted one candidate, then the coordinator allocated a newer one."""
    _r, coordinator, worker, task, source, row = follow_up(monkeypatch, tmp_path)
    stale = coordinator_candidate(coordinator, worker, task, 1)
    run(worker, "fetch", "-q", "origin", task["branch"])
    run(worker, "merge", "-q", "--ff-only", stale)
    run(coordinator, "checkout", "-q", "develop")
    commit(coordinator, "newer.txt", "develop moved again\n")
    run(coordinator, "push", "-q", "origin", "develop")
    run(coordinator, "checkout", "-q", "cand")
    run(coordinator, "reset", "-q", "--hard", "HEAD^")  # the coordinator discards its PATCH
    run(coordinator, "merge", "-q", "--no-ff", "-m", agent.INTEGRATION_MERGE, "develop")
    newer = row["headRefOid"] = allocate(coordinator, task["branch"], "-f")
    if merged:
        run(coordinator, "checkout", "-q", "develop")
        run(coordinator, "merge", "-q", "--no-ff", "-m", "Merge queued ticket", newer)
        run(coordinator, "push", "-q", "origin", "develop")
        row.update(state="MERGED", mergeCommit={"oid": run(coordinator, "rev-parse", "HEAD")})
        monkeypatch.setattr(agent, "publish_ship_handover", lambda *_a: True)
        monkeypatch.setattr(agent, "release_after_merge", lambda *_a: None)

    assert agent.resume_queued_shipment(task) == (0 if merged else 7)

    out = capsys.readouterr().out
    assert ("integrated at" if merged else "handed to serial integration") in out
    if merged:
        assert run(worker, "rev-parse", "HEAD") == row["mergeCommit"]["oid"]
    else:
        assert task["pending_pr"]["sha"] == source
    assert subprocess.run(["git", "-C", str(worker), "merge-base", "--is-ancestor",
                           stale, "HEAD"]).returncode == 1


def test_generated_patch_commits_are_history_and_hand_edits_are_refused(monkeypatch, tmp_path):
    _remote, coordinator, worker = seed_git(tmp_path)
    monkeypatch.setattr(agent, "ROOT", worker)
    ticket(worker)
    commit(worker, "feature.txt", "source\n")
    base = run(worker, "rev-parse", "origin/develop")
    version = worker / "src/version.py"

    def allocate(text: str) -> str:
        version.write_text(text, encoding="utf-8")
        run(worker, "add", "src/version.py")
        run(worker, "commit", "-qm", f"chore(version): advance shipment PATCH {agent.ship_patch.MARKER}")
        return run(worker, "rev-parse", "HEAD")

    def next_patch() -> str:
        return agent.ship_patch.shipment_source(version.read_text(encoding="utf-8"),
                                                run(worker, "rev-parse", "HEAD"))

    # A superseded candidate: generated, on no remote branch any more.
    allocate(next_patch())
    assert agent.release_metadata_edit(base, "HEAD", "") == ""
    # Develop's own PATCH commit arriving by merge is history too.
    run(coordinator, "fetch", "-q", "origin", "develop")
    (coordinator / "src/version.py").write_text("MAJOR = 1\nMINOR = 2\nPATCH = 60\n")
    run(coordinator, "commit", "-qam", f"chore(version): advance shipment PATCH {agent.ship_patch.MARKER}")
    run(coordinator, "push", "-q", "origin", "develop")
    run(worker, "fetch", "-q", "origin", "develop")
    run(worker, "merge", "-q", "-X", "theirs", "--no-edit", "origin/develop")
    assert agent.release_metadata_edit(run(worker, "rev-parse", "origin/develop"), "HEAD", "") == ""
    # The marker subject does not make a hand edit generated.
    allocate(version.read_text(encoding="utf-8").replace("PATCH = 60", "PATCH = 99"))
    assert agent.release_metadata_edit(base, "HEAD", "") == "src/version.py"


def _edit_and_restore_version(worker) -> str:
    """Two ordinary commits whose net diff is clean; returns the first."""
    kept = (worker / "src/version.py").read_text()
    commit(worker, "src/version.py", kept.replace("PATCH", "# edited\nPATCH", 1))
    first = run(worker, "rev-parse", "HEAD")
    commit(worker, "src/version.py", kept)
    return first


def test_ship_refuses_a_restored_version_edit_and_names_the_commit(monkeypatch, tmp_path, capsys):
    remote, _c, worker, task, source, _row = follow_up(monkeypatch, tmp_path)
    first = _edit_and_restore_version(worker)

    assert ship_unchecked() == 6

    out = capsys.readouterr().out
    assert f"RELEASE METADATA REFUSED: source history edits src/version.py in commit {first[:12]}." in out
    assert f"--force-with-lease=refs/heads/{task['branch']}:{source} origin" in out
    assert run(remote, "rev-parse", task["branch"]) == source


def test_a_pushed_head_with_a_restored_version_edit_is_not_requeued(monkeypatch, tmp_path, capsys):
    """The net diff is clean, so only the history shows what the coordinator refuses for good."""
    task, state, edits, worker, old, _new = queued(monkeypatch, tmp_path)
    first = _edit_and_restore_version(worker)
    state["headRefOid"] = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{task['branch']}")

    assert ship() == 7

    out = capsys.readouterr().out
    assert f"edits src/version.py in commit {first[:12]}" in out and "preserving receipt" in out
    assert task["pending_pr"]["sha"] == old and not edits
