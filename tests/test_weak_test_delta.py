"""Real disposable Git histories exercise the hosted changed-test ratchet."""
from pathlib import Path
import json
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import weak_test_delta as delta


def _git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        text=True).strip()


def _commit(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            path.unlink()
        else:
            path.write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "fixture")
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def history(tmp_path):
    _git(tmp_path, "init", "-q")
    base = _commit(tmp_path, {
        "docs/weak-test-baseline.json": json.dumps({"tests/test_old.py": {"no-assertion": 1}}),
        "tests/test_old.py": "def test_old():\n    pass\n",
        "tests/test_deleted.py": "def test_deleted():\n    pass\n",
        "tests/test_untouched.py": "def test_untouched():\n    pass\n",
    })
    return tmp_path, base


def test_changed_test_delta_rejects_new_weak_tests_and_preserves_old_baseline(history):
    root, base = history
    head = _commit(root, {
        "tests/test_old.py": "def test_old():\n    pass\n",
        "tests/test_new.py": "def test_new():\n    pass\n",
        "tests/test_deleted.py": None,
    })
    findings = delta.check_delta(root, base, head)
    assert [(f.path, f.rule) for f in findings] == [("tests/test_new.py", "no-assertion")]
    fixed = _commit(root, {"tests/test_new.py": "def test_new(x):\n    assert x == 2\n"})
    assert delta.check_delta(root, base, fixed) == []


def test_changed_test_delta_ignores_worktree_and_cannot_raise_candidate_baseline(history):
    root, base = history
    head = _commit(root, {
        "tests/test_old.py": "def test_old():\n    pass\ndef test_added():\n    pass\n",
        "docs/weak-test-baseline.json": json.dumps({"tests/test_old.py": {"no-assertion": 2}}),
    })
    (root / "tests/test_old.py").write_text("def test_fixed(x):\n    assert x == 2\n", encoding="utf-8")
    findings = delta.check_delta(root, base, head)
    weak = [f for f in findings if f.rule != "baseline-increase"]
    assert len(weak) == 2
    assert {f.path for f in weak} == {"tests/test_old.py"}
    assert sum(f.rule == "baseline-increase" for f in findings) == 1


def test_changed_test_delta_no_test_changes_and_invalid_refs(history):
    root, base = history
    head = _commit(root, {"README.md": "documentation"})
    assert delta.check_delta(root, base, head) == []
    with pytest.raises(ValueError, match="full commit SHAs"):
        delta.check_delta(root, "HEAD", head)


def test_baseline_only_commit_cannot_increase_allowances(history):
    root, base = history
    head = _commit(root, {delta.BASELINE_PATH: json.dumps({
        "tests/test_old.py": {"no-assertion": 2},
        "tests/test_new.py": {"tautology": 1},
    })})
    findings = delta.check_delta(root, base, head)
    assert [f.rule for f in findings] == ["baseline-increase", "baseline-increase"]
    assert all(f.path == delta.BASELINE_PATH for f in findings)
    assert any("tests/test_new.py" in f.message for f in findings)
    assert any("from 1 to 2" in f.message for f in findings)


def test_baseline_only_decrease_is_allowed(history):
    root, _ = history
    base = _commit(root, {"tests/test_old.py": "def test_old(x):\n    assert x == 2\n"})
    head = _commit(root, {delta.BASELINE_PATH: "{}"})
    assert delta.check_delta(root, base, head) == []


def test_baseline_only_decrease_rejects_unrepaired_existing_test(history):
    root, base = history
    head = _commit(root, {delta.BASELINE_PATH: "{}"})
    findings = delta.check_delta(root, base, head)
    assert [(f.path, f.rule) for f in findings] == [("tests/test_old.py", "no-assertion")]


@pytest.mark.parametrize("source,expected", [
    ("def test_old():\n    return 2\n", [("tests/test_old.py", "no-assertion")]),
    ("def test_old(x):\n    assert x == 2\n", []),
    (None, []),
])
def test_baseline_decrease_with_changed_or_removed_source(history, source, expected):
    root, base = history
    head = _commit(root, {delta.BASELINE_PATH: "{}", "tests/test_old.py": source})
    assert [(f.path, f.rule) for f in delta.check_delta(root, base, head)] == expected


def test_baseline_increase_cannot_offset_an_unearned_decrease(history):
    root, base = history
    head = _commit(root, {delta.BASELINE_PATH: json.dumps({
        "tests/test_new.py": {"no-assertion": 1},
    }), "tests/test_new.py": "def test_new():\n    pass\n"})
    assert [(f.path, f.rule) for f in delta.check_delta(root, base, head)] == [
        (delta.BASELINE_PATH, "baseline-increase"),
        ("tests/test_new.py", "no-assertion"),
        ("tests/test_old.py", "no-assertion"),
    ]


@pytest.mark.parametrize("value", [True, -1, 1.5, "2"])
def test_invalid_baseline_counts_fail_closed(history, value):
    root, base = history
    head = _commit(root, {delta.BASELINE_PATH: json.dumps({"tests/test_old.py": {"no-assertion": value}})})
    with pytest.raises(ValueError, match="invalid weak-test baseline counts"):
        delta.check_delta(root, base, head)


def test_missing_baseline_is_not_a_clean_delta(history):
    root, base = history
    head = _commit(root, {delta.BASELINE_PATH: None})
    with pytest.raises(subprocess.CalledProcessError):
        delta.check_delta(root, base, head)


def test_top_level_helper_is_checked_but_nested_helper_is_out_of_scope(history):
    root, base = history
    head = _commit(root, {
        "tests/portal_helper.py": "def test_weak():\n    pass\n",
        "tests/nested/test_nested.py": "def test_weak():\n    pass\n",
    })
    assert [(f.path, f.rule) for f in delta.check_delta(root, base, head)] == [
        ("tests/portal_helper.py", "no-assertion"),
    ]


def test_rule_change_checks_unchanged_python_inventory(history):
    root, _ = history
    base = _commit(root, {
        "scripts/ci/weak_test_guard.py": "# previous checker\n",
        "tests/portal_helper.py": "def test_weak():\n    pass\n",
        "tests/nested/test_nested.py": "def test_weak():\n    pass\n",
    })
    # Only policy changes, not test source. Existing unbaselined weak files
    # must be reconsidered under the current checker.
    head = _commit(root, {"scripts/ci/weak_test_guard.py": "# revised checker\n"})
    assert [(f.path, f.rule) for f in delta.check_delta(root, base, head)] == [
        ("tests/portal_helper.py", "no-assertion"),
        ("tests/test_deleted.py", "no-assertion"),
        ("tests/test_untouched.py", "no-assertion"),
    ]
    fixed = _commit(root, {
        "tests/portal_helper.py": "def test_weak(x):\n    assert x == 2\n",
        "tests/test_deleted.py": None,
        "tests/test_untouched.py": "def test_untouched(x):\n    assert x == 2\n",
    })
    assert delta.check_delta(root, base, fixed) == []
