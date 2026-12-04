"""#3461: finish reconciles a queued PR its owner rebased and the coordinator merged.

The serial coordinator integrates a PR's live head: it appends the generated
PATCH commit to the owner's rebased source (merging current develop into it
first when develop moved) and merges that into develop. If the owner did not
rerun ship after rebasing, the private receipt still names the pre-rebase
source. `finish` must re-point it under ship's conditions (clean worktree,
remote branch equal to the PR head, that head being HEAD or the coordinator's
integration of exactly HEAD, source-only) and fail closed otherwise.
Offline: temporary repos, faked `gh`.
"""
from __future__ import annotations

from test_agent_lifecycle import agent, commit, run
from test_agent_queue_requeue import _offline_private_clone, queued  # noqa: F401

PATCH_SUBJECT = "chore(version): advance shipment PATCH [sc-auto-patch]"


def _commit_as(cwd, filename, body, subject):
    (cwd / filename).write_text(body, encoding="utf-8")
    run(cwd, "add", filename)
    run(cwd, "commit", "-qm", subject)
    return run(cwd, "rev-parse", "HEAD")


def coordinator_merges(monkeypatch, tmp_path, *, develop_moved=False, patch_file="src/version.py"):
    """Queue PR #9 at `old`, owner rebases to `new`, coordinator integrates `new` and merges."""
    task, state, _edits, worker, old, new = queued(monkeypatch, tmp_path)
    branch = task["branch"]
    coord = tmp_path / "agent-a"
    run(coord, "fetch", "-q", "origin", branch, "develop")
    run(coord, "checkout", "-q", "-B", "develop", "origin/develop")
    if develop_moved:
        commit(coord, "later.txt", "unrelated\n")
        run(coord, "push", "-q", "origin", "develop")
        run(coord, "checkout", "-q", "-B", "cand", "develop")
        run(coord, "merge", "-q", "--no-ff", "-m", agent.INTEGRATION_MERGE, new)
    else:
        run(coord, "checkout", "-q", "-B", "cand", new)
    tip = _commit_as(coord, patch_file, "MAJOR = 1\nMINOR = 2\nPATCH = 52\n", PATCH_SUBJECT)
    run(coord, "push", "-q", "-f", "origin", f"HEAD:{branch}")
    run(coord, "checkout", "-q", "develop")
    run(coord, "merge", "-q", "--no-ff", "-m", f"Merge pull request #9 from {branch} (Refs #584)", tip)
    merge = run(coord, "rev-parse", "HEAD")
    run(coord, "push", "-q", "origin", "HEAD:develop")
    state.update(state="MERGED", headRefOid=tip, mergeCommit={"oid": merge})
    posted = []
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *a: posted.append(a) or True)
    monkeypatch.setattr(agent, "issue_comments", lambda n: [])
    monkeypatch.setattr(agent, "gh", lambda *a: {"id": 1})
    monkeypatch.setattr(agent, "release", lambda *a, **k: None)
    monkeypatch.setattr(agent, "reclaim_issue_worktrees", lambda n: None)
    return task, state, worker, old, new, tip, merge, posted


def finish():
    return agent.cmd_finish(agent.build_parser().parse_args(
        ["finish", "--done", "landed", "--next", "none", "--verification", "not run (unverified)"]))


def test_finish_reconciles_rebased_head_the_coordinator_merged(monkeypatch, tmp_path, capsys):
    task, _state, worker, old, new, _tip, merge, posted = coordinator_merges(monkeypatch, tmp_path)
    assert old != new
    assert finish() == 0
    out = capsys.readouterr().out
    assert f"re-pointed {old[:12]} -> {new[:12]}" in out and f"integrated at {merge[:12]}" in out
    assert "pending_pr" not in task
    assert posted and posted[0][1] == merge
    assert run(worker, "rev-parse", "HEAD") == merge


def test_finish_reconciles_when_coordinator_merged_develop_into_the_rebased_head(monkeypatch, tmp_path):
    task, _state, worker, _old, _new, _tip, merge, posted = coordinator_merges(
        monkeypatch, tmp_path, develop_moved=True)
    assert finish() == 0
    assert "pending_pr" not in task and posted[0][1] == merge


def refused(task, old, capsys):
    assert finish() == 7
    assert "preserving receipt" in capsys.readouterr().out
    assert task["pending_pr"]["sha"] == old


def test_refuses_when_the_integrated_tail_is_not_only_a_version_commit(monkeypatch, tmp_path, capsys):
    task, _state, _worker, old, *_rest = coordinator_merges(monkeypatch, tmp_path, patch_file="extra.txt")
    refused(task, old, capsys)


def test_refuses_when_remote_branch_differs_from_the_merged_pr_head(monkeypatch, tmp_path, capsys):
    task, state, _worker, old, *_rest = coordinator_merges(monkeypatch, tmp_path)
    state["headRefOid"] = "f" * 40
    refused(task, old, capsys)


def test_refuses_when_local_head_is_not_the_integrated_source(monkeypatch, tmp_path, capsys):
    task, _state, worker, old, *_rest = coordinator_merges(monkeypatch, tmp_path)
    commit(worker, "local.txt", "never shipped\n")
    refused(task, old, capsys)


def test_refuses_a_dirty_worktree(monkeypatch, tmp_path, capsys):
    task, _state, worker, old, *_rest = coordinator_merges(monkeypatch, tmp_path)
    (worker / "stray.txt").write_text("untracked\n")
    refused(task, old, capsys)


def test_refuses_a_merged_head_that_edits_release_metadata(monkeypatch, tmp_path, capsys):
    task, state, _edits, worker, old, _new = queued(monkeypatch, tmp_path)
    commit(worker, "CHANGELOG.md", "hand edit\n")
    head = run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "-f", "origin", f"HEAD:{task['branch']}")
    coord = tmp_path / "agent-a"
    run(coord, "fetch", "-q", "origin", "develop", task["branch"])
    run(coord, "checkout", "-q", "-B", "develop", "origin/develop")
    run(coord, "merge", "-q", "--no-ff", "-m", "Merge pull request #9 (Refs #584)", head)
    run(coord, "push", "-q", "origin", "HEAD:develop")
    state.update(state="MERGED", headRefOid=head, mergeCommit={"oid": run(coord, "rev-parse", "HEAD")})
    refused(task, old, capsys)


def test_finish_on_an_open_rebased_pr_still_re_hands_it(monkeypatch, tmp_path, capsys):
    task, _state, _edits, _worker, _old, new = queued(monkeypatch, tmp_path)
    assert finish() == 7
    assert "handed to serial integration" in capsys.readouterr().out
    assert task["pending_pr"]["sha"] == new


# --- #3560: HEAD already integrated by the merged PR, but not the receipt's source -------------

def _integrate_with_two_develop_merges(monkeypatch, tmp_path):
    """#3367 shape: the owner added a follow-up commit after queueing, and the coordinator
    integrated it with more than one develop merge, so the PR head is no coordinator_tail of HEAD."""
    task, state, _edits, worker, old, new = queued(monkeypatch, tmp_path)
    branch = task["branch"]
    follow = commit(worker, "follow.txt", "page drop guard\n") or run(worker, "rev-parse", "HEAD")
    run(worker, "push", "-q", "origin", f"HEAD:{branch}")
    coord = tmp_path / "agent-a"
    run(coord, "fetch", "-q", "origin", branch, "develop")
    run(coord, "checkout", "-q", "-B", "develop", "origin/develop")
    run(coord, "checkout", "-q", "-B", "cand", follow)
    for n in (1, 2):  # develop moved twice while the PR waited
        run(coord, "checkout", "-q", "develop")
        commit(coord, f"later{n}.txt", "unrelated\n")
        run(coord, "push", "-q", "origin", "develop")
        run(coord, "checkout", "-q", "cand")
        run(coord, "merge", "-q", "--no-ff", "-m", agent.INTEGRATION_MERGE, "develop")
    tip = _commit_as(coord, "src/version.py", "MAJOR = 1\nMINOR = 2\nPATCH = 53\n", PATCH_SUBJECT)
    run(coord, "push", "-q", "-f", "origin", f"HEAD:{branch}")
    run(coord, "checkout", "-q", "develop")
    run(coord, "merge", "-q", "--no-ff", "-m", f"Merge pull request #9 from {branch} (Refs #584)", tip)
    merge = run(coord, "rev-parse", "HEAD")
    run(coord, "push", "-q", "origin", "HEAD:develop")
    run(coord, "push", "-q", "origin", f":{branch}")  # GitHub deletes the merged head branch
    state.update(state="MERGED", headRefOid=tip, mergeCommit={"oid": merge})
    posted = []
    monkeypatch.setattr(agent, "publish_ship_handover", lambda *a: posted.append(a) or True)
    monkeypatch.setattr(agent, "issue_comments", lambda n: [])
    monkeypatch.setattr(agent, "gh", lambda *a: {"id": 1})
    monkeypatch.setattr(agent, "release", lambda *a, **k: None)
    monkeypatch.setattr(agent, "reclaim_issue_worktrees", lambda n: None)
    return task, worker, old, follow, merge, posted


def test_merged_pr_containing_head_reconciles_even_after_branch_deletion(monkeypatch, tmp_path, capsys):
    """Red before #3560: exit 7 'queued delivery identity … not confirmed' for an integrated HEAD."""
    task, worker, old, follow, merge, posted = _integrate_with_two_develop_merges(monkeypatch, tmp_path)
    assert run(worker, "rev-parse", "HEAD") == follow != old
    assert finish() == 0
    out = capsys.readouterr().out
    assert f"re-pointed {old[:12]} -> {follow[:12]}" in out and f"integrated at {merge[:12]}" in out
    assert "pending_pr" not in task
    assert posted and posted[0][1] == merge
    assert run(worker, "rev-parse", "HEAD") == merge


def test_unshipped_local_commit_beyond_the_merged_pr_still_refuses(monkeypatch, tmp_path, capsys):
    task, worker, old, _follow, _merge, _posted = _integrate_with_two_develop_merges(monkeypatch, tmp_path)
    commit(worker, "local.txt", "never shipped\n")
    refused(task, old, capsys)
