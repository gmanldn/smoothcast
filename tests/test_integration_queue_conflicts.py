"""Integration conflict memo (#3544): retry a real conflict only when the head or develop moves."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q  # noqa: E402


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "develop")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "T")
    (r / "a.py").write_text("x = 0\n")
    (r / "b.py").write_text("y = 0\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "root")
    root = _git(r, "rev-parse", "HEAD")
    (r / "a.py").write_text("x = 1\n")
    _git(r, "commit", "-qam", "develop edits a")
    base = _git(r, "rev-parse", "HEAD")
    _git(r, "checkout", "-q", "-b", "ticket", root)
    (r / "a.py").write_text("x = 2\n")
    _git(r, "commit", "-qam", "ticket edits a")
    source = _git(r, "rev-parse", "HEAD")
    _git(r, "update-ref", "refs/remotes/origin/develop", base)
    monkeypatch.chdir(r)
    return r, base, source


def test_merge_tree_names_the_conflicted_paths(repo):
    _r, base, source = repo
    with pytest.raises(q.Conflict) as exc:
        q.merge_tree(base, source)
    assert exc.value.paths == ["a.py"] and "a.py" in str(exc.value)


def test_conflict_is_commented_once_per_head_and_conflict_set(repo, monkeypatch, tmp_path):
    _r, base, source = repo
    posted = []
    monkeypatch.setattr(q, "gh", lambda *args: posted.append(args) or "")
    memo = tmp_path / "memo.json"
    for _ in range(3):
        q.remember_conflict(7, "sc/issue-7-x", source, base, ["a.py"], True, memo)
    assert len(posted) == 1
    body = posted[0][posted[0].index("--body") + 1]
    assert "`a.py`" in body and source[:12] in body
    assert "agent.py recover 7" in body and "git merge origin/develop" in body
    assert "agent.py ship" in body and "--force" not in body and "git rebase" not in body
    entry = json.loads(memo.read_text())["7"]
    assert entry["paths"] == ["a.py"] and isinstance(entry["since"], int)
    assert entry["head"] == source and entry["blobs"] == {"a.py": _git(repo[0], "rev-parse", f"{base}:a.py")}
    q.remember_conflict(7, "sc/issue-7-x", "f" * 40, base, ["a.py"], True, memo)  # new head: new comment
    assert len(posted) == 2
    q.remember_conflict(8, "sc/issue-8-x", source, base, ["a.py"], False, memo)  # dry run never comments
    assert len(posted) == 2


def test_memo_holds_until_the_head_or_a_conflicted_develop_path_changes(repo, monkeypatch, tmp_path):
    r, base, source = repo
    monkeypatch.setattr(q, "gh", lambda *args: "")
    memo_path = tmp_path / "memo.json"
    monkeypatch.setattr(q, "_conflicts_path", lambda: memo_path)
    q.remember_conflict(7, "sc/issue-7-x", source, base, ["a.py"], True)
    tip = {"sha": base}
    monkeypatch.setattr(q, "remote_base", lambda: tip["sha"])
    monkeypatch.setattr(q, "refresh", lambda: _git(r, "update-ref", "refs/remotes/origin/develop", tip["sha"])
                        or tip["sha"])
    assert q.remembered_conflict(7, source)
    assert not q.remembered_conflict(7, "e" * 40)  # the owner pushed: try again
    _git(r, "checkout", "-q", "develop")
    (r / "b.py").write_text("y = 1\n")
    _git(r, "commit", "-qam", "develop edits only b")
    tip["sha"] = _git(r, "rev-parse", "HEAD")
    assert q.remembered_conflict(7, source)  # develop moved elsewhere: still the same conflict
    (r / "a.py").write_text("x = 3\n")
    _git(r, "commit", "-qam", "develop edits a again")
    tip["sha"] = _git(r, "rev-parse", "HEAD")
    assert not q.remembered_conflict(7, source)  # a conflicted path changed: retry


def test_sweep_skips_a_remembered_conflict_silently_and_retries_a_new_head(monkeypatch, capsys, tmp_path):
    memo_path = tmp_path / "memo.json"
    memo_path.write_text(json.dumps({"7": {"head": "a" * 40, "blobs": {}, "commented": ["a.py"]},
                                     "99": {"head": "b" * 40, "blobs": {}}}))
    monkeypatch.setattr(q, "_conflicts_path", lambda: memo_path)
    monkeypatch.setattr(q, "pressure", lambda *a, **k: "")
    monkeypatch.setattr(q, "gh", lambda *args: json.dumps([{"number": 7}]))
    heads = {"head": "a" * 40}
    attempts = []
    monkeypatch.setattr(q, "integrate_with_retry", lambda n, apply, holder=None: (
        attempts.append(n), (_ for _ in ()).throw(q.Unchanged("same")) if heads["head"] == "a" * 40 else True)[1])
    q.sweep(True, 5)
    assert "preserved" not in capsys.readouterr().out
    assert "99" not in json.loads(memo_path.read_text())  # PRs that left the queue are forgotten
    heads["head"] = "c" * 40
    q.sweep(True, 5)
    assert attempts == [7, 7]


def test_a_real_source_conflict_in_prepare_is_remembered(repo, monkeypatch, tmp_path):
    _r, base, source = repo
    seen = []
    impact = []
    monkeypatch.setattr(q, "remember_conflict", lambda *a: seen.append(a))
    monkeypatch.setattr(q, "require_lease", lambda holder: None)
    monkeypatch.setattr(q, "inspect", lambda n: {"headRefName": "sc/issue-7-x", "headRefOid": source,
                                                   "body": "source declaration"})
    monkeypatch.setattr(q.review_handoff, "report_test_impact",
                        lambda number, head, body: impact.append((number, head, body)))
    monkeypatch.setattr(q, "remembered_conflict", lambda n, h: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda branch, head: base)
    with pytest.raises(q.Conflict):
        q.integrate(7, True, "holder")
    assert seen and seen[0][4] == ["a.py"]
    assert impact == [(7, source, "source declaration")]
    assert os.path.basename(str(q.CONFLICTS_NAME)) == "sc-integration-conflicts.json"


def test_integrate_makes_no_git_call_for_the_memo_without_coordinator_state(monkeypatch):
    """Library/test use has no state path: the memo is off and costs no git or gh call."""
    monkeypatch.setattr(q, "_state_path", [None])
    monkeypatch.setattr(q, "git", lambda *a, **k: (_ for _ in ()).throw(AssertionError(a)))
    monkeypatch.setattr(q, "gh", lambda *a, **k: (_ for _ in ()).throw(AssertionError(a)))
    assert q.remembered_conflict(7, "a" * 40) is False
    q.remember_conflict(7, "sc/issue-7-x", "a" * 40, "b" * 40, ["a.py"], True)  # no comment, no write
