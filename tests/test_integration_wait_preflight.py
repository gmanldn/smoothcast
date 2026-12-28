"""Read-only lookahead while the serial candidate awaits hosted checks."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q


def test_lookahead_is_bounded_and_reuses_exact_pair(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    base = "a" * 40
    heads = {n: f"{n:040x}" for n in range(2, 8)}
    fetched, checked = [], []
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": f"sc/issue-{n}-work", "headRefOid": heads[n]})
    def fetch(branch, head):
        fetched.append((branch, head))
        return base
    monkeypatch.setattr(q, "refresh_ticket", fetch)
    monkeypatch.setattr(q, "merge_tree", lambda b, h: checked.append((b, h)))
    monkeypatch.setattr(q, "pressure", lambda: "")
    q.preflight_waiting(list(heads))
    assert len(fetched) == len(checked) == q.LOOKAHEAD_LIMIT
    q.preflight_waiting(list(heads))
    assert len(fetched) == len(checked) == 2 * q.LOOKAHEAD_LIMIT
    q.preflight_waiting(list(heads))
    assert len(checked) == len(heads)
    q._lookahead_observed.clear()  # simulate cooldown expiry
    heads[2] = "e" * 40
    q.preflight_waiting(list(heads))
    assert checked[-1] == (base, heads[2])


def test_lookahead_does_not_cache_failed_or_moving_inputs(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    base, head = "a" * 40, "b" * 40
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": "sc/issue-2-work", "headRefOid": head})
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: "c" * 40)
    def forbidden(*args):
        raise AssertionError("moving base must not be inspected")
    monkeypatch.setattr(q, "merge_tree", forbidden)
    q.preflight_waiting([2])
    assert not q._lookahead_seen
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: base)
    def failure(*args):
        raise q.Refused("object read failed")
    monkeypatch.setattr(q, "merge_tree", failure)
    q.preflight_waiting([2])
    assert not q._lookahead_seen


def test_pending_candidate_preserved_while_younger_prs_preflight(monkeypatch):
    seen = []
    monkeypatch.setattr(q, "conflicts_load", lambda: {})
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "integrate_with_retry", lambda n, *args: seen.append(n) or False)
    monkeypatch.setattr(q, "preflight_waiting", lambda rows: seen.append(tuple(rows)))
    monkeypatch.setattr(q, "preview_chain", lambda rows: seen.append(("preview", tuple(rows))))
    assert q.sweep(True, 10, "holder", rows=[1, 2, 3])
    assert seen == [1, (2, 3), ("preview", (1, 2, 3))]
    seen.clear()
    assert q.sweep(False, 10, rows=[1, 2, 3])
    assert seen == [1]


def test_chain_preview_is_off_by_default(monkeypatch):
    monkeypatch.delenv("SC_INTEGRATION_SPECULATIVE_DEPTH", raising=False)
    monkeypatch.setattr(q, "inspect", lambda n: (_ for _ in ()).throw(AssertionError("remote read")))
    q.preview_chain([1, 2])


def test_chain_preview_counts_only_a_clean_ordered_prefix(monkeypatch, capsys):
    base = "a" * 40
    heads = {1: "b" * 40, 2: "c" * 40, 3: "d" * 40, 4: "e" * 40}
    merges, commits = [], []
    monkeypatch.setenv("SC_INTEGRATION_SPECULATIVE_DEPTH", "4")
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": f"sc/issue-{n}-work", "headRefOid": heads[n]})
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head: base)
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "validate", lambda *args: None)
    def merge(parent, head):
        merges.append((parent, head))
        if head == heads[4]:
            raise q.Conflict(["shared.py"])
        return "f" * 40
    monkeypatch.setattr(q, "merge_tree", merge)
    def commit(tree, parents, message):
        commits.append((tree, parents, message))
        return str(len(commits)) * 40
    monkeypatch.setattr(q, "commit_tree", commit)
    q.preview_chain([1, 2, 3, 4])
    assert merges == [(heads[1], heads[2]), ("1" * 40, heads[3]),
                      ("2" * 40, heads[4])]
    assert len(commits) == 2
    assert "would chain 2 younger PR(s); advisory only" in capsys.readouterr().out


def test_chain_preview_refuses_an_unvalidated_pending_head(monkeypatch):
    monkeypatch.setenv("SC_INTEGRATION_SPECULATIVE_DEPTH", "2")
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": f"sc/issue-{n}-work", "headRefOid": "b" * 40})
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head: "a" * 40)
    monkeypatch.setattr(q, "validate", lambda *args: (_ for _ in ()).throw(q.Refused("not published")))
    monkeypatch.setattr(q, "merge_tree", lambda *args: (_ for _ in ()).throw(AssertionError("merged")))
    q.preview_chain([1, 2])


def test_advisory_polling_cooldown_and_new_arrival(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    now = [100.0]
    seen, bases = [], []
    monkeypatch.setattr(q.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "remote_base", lambda: bases.append(1) or "a" * 40)
    def unavailable(n):
        seen.append(n)
        raise q.Refused("temporary API failure")
    monkeypatch.setattr(q, "inspect", unavailable)
    q.preflight_waiting([])
    assert not bases
    q.preflight_waiting([2])
    q.preflight_waiting([2])
    assert seen == [2] and len(bases) == 1
    q.preflight_waiting([2, 3])
    assert seen == [2, 3]
    now[0] += q.LOOKAHEAD_COOLDOWN
    q.preflight_waiting([2, 3])
    assert seen == [2, 3, 2, 3]


def test_base_probe_failure_backoff(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "_lookahead_base_retry_at", float("-inf"))
    now = [100.0]
    calls = []
    monkeypatch.setattr(q.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(q, "pressure", lambda: "")
    def unavailable():
        calls.append(now[0])
        raise q.Refused("remote unavailable")
    monkeypatch.setattr(q, "remote_base", unavailable)
    q.preflight_waiting([2])
    q.preflight_waiting([2, 3])
    assert calls == [100.0]
    now[0] += q.LOOKAHEAD_COOLDOWN
    q.preflight_waiting([2, 3])
    assert len(calls) == 2


def test_base_movement_retains_already_fetched_immutable_pair(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "_lookahead_base_retry_at", float("-inf"))
    base, first, second = "a" * 40, "b" * 40, "c" * 40
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "remote_base", lambda: base)
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": f"sc/issue-{n}-work",
        "headRefOid": first if n == 2 else second})
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head:
                        base if head == first else "d" * 40)
    checked = []
    monkeypatch.setattr(q, "merge_tree", lambda b, h: checked.append((b, h)))
    q.preflight_waiting([2, 3])
    assert checked == [(base, first)]
    assert (base, first) in q._lookahead_seen
    assert (base, second) not in q._lookahead_seen


def test_preflight_issues_only_read_commands_and_private_ref_fetches(monkeypatch):
    """No push, PR write, comment, merge or candidate-ref write leaves the host."""
    import json
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "_lookahead_base_retry_at", float("-inf"))
    monkeypatch.setattr(q, "pressure", lambda: "")
    base = "a" * 40
    heads = {n: f"{n:040x}" for n in (2, 3)}
    calls = []

    def fake_run(*args, env=None, data=None, codes=None):
        args = [a for a in args if a not in ("-c", "core.hooksPath=/dev/null")]
        calls.append(tuple(args))
        verb = args[1]
        if args[0] == "gh":
            number = int(args[3])
            return json.dumps({
                "number": number, "headRefName": f"sc/issue-{number}-work",
                "headRefOid": heads[number], "baseRefName": "develop",
                "isCrossRepository": False, "isDraft": False, "state": "OPEN",
                "labels": [{"name": q.LABEL}], "autoMergeRequest": None})
        if verb == "ls-remote":
            return f"{base}\trefs/heads/develop"
        if verb == "rev-parse":
            assert args[2:] == ["refs/sc-integration/candidate", "refs/remotes/origin/develop"]
            return f"{heads[int(open_refs[-1])]}\n{base}"
        if verb == "merge-tree":
            tree = "c" * 40
            return (0, tree) if codes else tree
        return ""

    open_refs = []
    real_refresh = q.refresh_ticket

    def tracked(branch, head):
        open_refs.append(int(branch.split("-")[1]))
        return real_refresh(branch, head)

    monkeypatch.setattr(q, "run", fake_run)
    monkeypatch.setattr(q, "refresh_ticket", tracked)
    q.preflight_waiting([2, 3])
    assert len(q._lookahead_seen) == 2
    verbs = {c[1] for c in calls}
    assert verbs <= {"pr", "ls-remote", "fetch", "rev-parse", "merge-tree", "view"}
    assert [c for c in calls if c[0] == "gh"] and all(c[1:3] == ("pr", "view") for c in calls if c[0] == "gh")
    for call in (c for c in calls if c[1] == "fetch"):
        targets = [a for a in call if a.startswith("+refs/")]
        assert targets and all(
            t.endswith(("refs/remotes/origin/develop", "refs/sc-integration/candidate"))
            for t in targets)
        assert "--atomic" in call and "push" not in call


def test_advisory_deadline_caps_command_time_and_restores_authoritative_timeout(monkeypatch):
    import subprocess

    now = [100.0]
    calls = []

    def command(args, **kwargs):
        calls.append(kwargs["timeout"])
        return subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(q.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(q.subprocess, "run", command)

    def advisory(_numbers):
        assert q.run("git", "show") == "ok"
        now[0] += 4
        assert q.run("git", "show") == "ok"
        now[0] += 2
        try:
            q.run("git", "show")
        except q.Refused:
            pass
        else:
            raise AssertionError("expired advisory command was launched")

    monkeypatch.setattr(q, "_preflight_waiting", advisory)
    q.preflight_waiting([2])
    assert q.run("git", "show") == "ok"
    assert calls == [6.0, 2.0, 45.0]
    assert q._advisory_deadline.get() is None


def test_lookahead_worker_inherits_deadline_and_never_launches_late_git(monkeypatch):
    q._lookahead_seen.clear()
    q._lookahead_observed.clear()
    monkeypatch.setattr(q, "_lookahead_base_retry_at", float("-inf"))
    now = [100.0]
    deadlines = []
    monkeypatch.setattr(q.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(q, "pressure", lambda: "")
    monkeypatch.setattr(q, "remote_base", lambda: "a" * 40)
    monkeypatch.setattr(q, "inspect", lambda n: {
        "headRefName": "sc/issue-2-work", "headRefOid": "b" * 40})

    def refresh(*args):
        now[0] += 6
        return "a" * 40

    def merge(*args):
        deadlines.append(q._advisory_deadline.get())
        q.run("git", "merge-tree")

    monkeypatch.setattr(q, "refresh_ticket", refresh)
    monkeypatch.setattr(q, "merge_tree", merge)
    monkeypatch.setattr(q.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("late subprocess")))
    q.preflight_waiting([2])
    assert deadlines == [106.0]
    assert not q._lookahead_seen
    assert q._advisory_deadline.get() is None
