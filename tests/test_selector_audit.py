"""The nightly audit names tests a full run found red that selection skipped (#2106)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import selector_audit as audit


def _run(sha: str, **outcomes: str):
    modules = {f"tests.{name}": Counter({outcome: 1}) for name, outcome in outcomes.items()}
    return audit.bc.HostedRun(1, sha, sha, modules)


TESTS = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]


def test_only_newly_red_unpicked_tests_are_misses():
    before = _run("a", test_a="passed", test_b="passed", test_c="failure")
    after = _run("b", test_a="failure", test_b="error", test_c="failure")
    fresh, missed = audit.misses(TESTS, before, after, picked={"tests/test_a.py"}, excused=set())
    assert fresh == ["tests/test_a.py", "tests/test_b.py"]
    assert missed == ["tests/test_b.py"]
    assert audit.misses(TESTS, before, after, set(), {"tests/test_a.py", "tests/test_b.py"}) == ([], [])


def test_focused_runs_are_not_full_and_too_little_evidence_is_not_audited():
    full = _run("c", test_a="passed", test_b="passed", test_c="passed")
    focused = _run("b", test_a="passed")
    assert audit.is_full(full, TESTS) and not audit.is_full(focused, TESTS)
    with pytest.raises(audit.NotAudited):
        audit.full_pair([full, focused], lambda sha: TESTS, lambda old, new: True)


def test_pair_skips_reruns_and_unrelated_history():
    ok = {"test_a": "passed", "test_b": "passed", "test_c": "passed"}
    runs = [_run("new", **ok), _run("new", **ok), _run("side", **ok), _run("old", **ok)]
    previous, newest = audit.full_pair(runs, lambda sha: TESTS, lambda old, new: old == "old")
    assert (previous.sha, newest.sha) == ("old", "new")


def test_allocator_commits_do_not_count_as_source_changes(monkeypatch):
    log = ("\0fix: thing\n\nsrc/a.py\n\0chore(version): advance shipment PATCH [sc-auto-patch]"
           "\n\nsrc/version.py\npyproject.toml\n")
    monkeypatch.setattr(audit, "_git", lambda *args, **kw: log)
    assert audit.changed_between("a", "b") == ["src/a.py"]


def test_no_evidence_exits_not_audited(monkeypatch, capsys):
    monkeypatch.setattr(audit.bc, "fetch_hosted_runs", lambda *args: [])
    assert audit.main([]) == 2
    assert "not_audited" in capsys.readouterr().out


def test_a_fail_closed_selection_cannot_miss_and_says_it_was_full(tmp_path):
    for rel, text in {"src/widget.py": "X = 1\n", "src/other.py": "Y = 2\n",
                      "tests/conftest.py": "import other\n",
                      "tests/test_uses.py": "import widget\n",
                      "tests/test_far.py": "Z = 3\n"}.items():
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(text)
    picked, named, verdict = audit.picked_for(["src/widget.py", "src/other.py"], tmp_path)
    assert "tests/test_far.py" in picked and "tests/test_far.py" not in named
    assert "tests/test_uses.py" in named and verdict["selection_full"] is True
    picked, named, verdict = audit.picked_for(["src/widget.py"], tmp_path)
    assert verdict["selection_full"] is False and picked == {"tests/test_uses.py"}
