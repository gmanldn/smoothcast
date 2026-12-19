"""Coordinator conflict resolution: only provable merges are made; judgement calls stay conflicts."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

needs_tomllib = pytest.mark.skipif(sys.version_info < (3, 11), reason="pyproject merges need tomllib (3.11+)")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import conflict_resolver as cr
import integration_queue as q


def dump(data, indent=2):
    return json.dumps(data, indent=indent) + "\n"


def test_identical_edits_resolve_and_one_sided_deletes_do_not():
    assert cr.resolve("a.py", "x\n", "y\n", "y\n") == "y\n"
    assert cr.resolve("a.py", "x\n", None, "y\n") is None
    assert cr.resolve("a.py", "x\n", "y\n", "z\n") is None
    assert cr.resolve("a.py", None, "y\n", "z\n") is None


def test_json_changes_to_different_keys_merge_and_keep_the_layout():
    base = dump({"a": 1, "b": 2, "c": {"x": 1, "y": 1}})
    ours = dump({"a": 5, "b": 2, "c": {"x": 1, "y": 1}})
    theirs = dump({"a": 1, "b": 2, "c": {"x": 1, "y": 9}, "d": 4})
    merged = cr.resolve("docs/b.json", base, ours, theirs)
    assert merged == dump({"a": 5, "b": 2, "c": {"x": 1, "y": 9}, "d": 4})


def test_json_same_key_changed_differently_is_a_real_conflict():
    base, ours, theirs = (dump({"a": n}) for n in (1, 2, 3))
    assert cr.resolve("b.json", base, ours, theirs) is None


def test_json_deleted_on_one_side_and_edited_on_the_other_is_a_conflict():
    base = dump({"a": 1, "b": 1})
    assert cr.resolve("b.json", base, dump({"a": 1}), dump({"a": 1, "b": 2})) is None
    assert cr.resolve("b.json", base, dump({"a": 1}), dump({"a": 1, "b": 1, "c": 3})) == dump({"a": 1, "c": 3})


def test_json_in_an_unknown_layout_or_invalid_text_is_left_alone():
    base = '{"a":1,\n "b":2}\n'
    assert cr.resolve("b.json", base, '{"a":3,\n "b":2}\n', '{"a":1,\n "b":4}\n') is None
    assert cr.resolve("b.json", "{", "{x", "{y") is None


PYPROJECT = 'name = "x"\nmodules = [\n    "alpha",\n    "gamma",\n]\n'


@needs_tomllib
def test_pyproject_lists_both_sides_extended_are_unioned_in_order():
    ours = PYPROJECT.replace('    "gamma",\n', '    "beta",\n    "gamma",\n')
    theirs = PYPROJECT.replace('    "gamma",\n', '    "beta2",\n    "gamma",\n')
    merged = cr.resolve("pyproject.toml", PYPROJECT, ours, theirs)
    assert merged == PYPROJECT.replace('    "gamma",\n', '    "beta",\n    "beta2",\n    "gamma",\n')


@needs_tomllib
def test_pyproject_both_adding_the_same_line_keeps_it_once():
    both = PYPROJECT.replace('    "gamma",\n', '    "beta",\n    "gamma",\n')
    assert cr.resolve("pyproject.toml", PYPROJECT, both, both) == both
    theirs = both.replace('    "beta",\n', '    "beta",\n    "delta",\n')
    assert cr.resolve("pyproject.toml", PYPROJECT, both, theirs) == theirs


def test_pyproject_a_changed_line_or_non_list_insert_is_a_conflict():
    ours = PYPROJECT.replace('"alpha"', '"alpha2"')
    theirs = PYPROJECT.replace('    "gamma",\n', '    "beta",\n    "gamma",\n')
    assert cr.resolve("pyproject.toml", PYPROJECT, ours, theirs) is None
    a = PYPROJECT.replace('name = "x"\n', 'name = "x"\nversion = "1"\n')
    b = PYPROJECT.replace('name = "x"\n', 'name = "x"\nlicense = "MIT"\n')
    assert cr.resolve("pyproject.toml", PYPROJECT, a, b) is None


def test_pyproject_that_stops_parsing_is_refused():
    a = PYPROJECT.replace('    "gamma",\n', '    "beta",\n    "gamma",\n')
    b = PYPROJECT.replace('    "gamma",\n', '    "beta",,\n    "gamma",\n')
    assert cr.resolve("pyproject.toml", PYPROJECT, a, b) is None


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "develop")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "T")
    monkeypatch.chdir(r)
    return r


def _commit(repo, files, message):
    for name, text in files.items():
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


@needs_tomllib
def test_merge_tree_resolves_a_baseline_and_pyproject_conflict_end_to_end(repo):
    base_files = {"b.json": dump({"a": 1, "b": 1}), "pyproject.toml": PYPROJECT, "code.py": "x = 1\n"}
    root = _commit(repo, base_files, "root")
    develop = _commit(repo, {"b.json": dump({"a": 2, "b": 1}),
                             "pyproject.toml": PYPROJECT.replace('    "gamma",\n', '    "beta",\n    "gamma",\n')}, "develop")
    _git(repo, "checkout", "-q", "-b", "ticket", root)
    source = _commit(repo, {"b.json": dump({"a": 1, "b": 7}),
                            "pyproject.toml": PYPROJECT.replace('    "gamma",\n', '    "beta2",\n    "gamma",\n')}, "ticket")
    tree = q.merge_tree(develop, source)
    assert _git(repo, "show", f"{tree}:b.json") == dump({"a": 2, "b": 7}).strip()
    assert '"beta",\n    "beta2",' in _git(repo, "show", f"{tree}:pyproject.toml")
    assert _git(repo, "show", f"{tree}:code.py") == "x = 1"


def test_merge_tree_names_only_the_paths_a_human_must_resolve(repo):
    root = _commit(repo, {"b.json": dump({"a": 1, "b": 1}), "code.py": "x = 0\n"}, "root")
    develop = _commit(repo, {"b.json": dump({"a": 2, "b": 1}), "code.py": "x = 1\n"}, "develop")
    _git(repo, "checkout", "-q", "-b", "ticket", root)
    source = _commit(repo, {"b.json": dump({"a": 1, "b": 3}), "code.py": "x = 2\n"}, "ticket")
    with pytest.raises(q.Conflict) as exc:
        q.merge_tree(develop, source)
    assert exc.value.paths == ["code.py"]


def test_pyproject_is_not_resolved_where_tomllib_is_unavailable(monkeypatch):
    """Python 3.10 has no tomllib: the unprovable merge stays a conflict instead of breaking the import."""
    monkeypatch.setitem(sys.modules, "tomllib", None)
    a = PYPROJECT.replace('    "gamma",\n', '    "beta",\n    "gamma",\n')
    b = PYPROJECT.replace('    "gamma",\n', '    "beta2",\n    "gamma",\n')
    assert cr.resolve("pyproject.toml", PYPROJECT, a, b) is None
