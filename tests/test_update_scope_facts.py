"""Restart-scope recording and offline exposure (#1974)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as A  # noqa: E402
import managed_generations as mg  # noqa: E402
import update_facts as uf  # noqa: E402
import update_status as us  # noqa: E402

RUNNING = "b" * 40
CANDIDATE = "c" * 40

VERSION_OLD = ('MAJOR = 2\nMINOR = 4\nPATCH = 40\nBUILD_ALLOCATION = "'
               + "a" * 40 + '"\n__version__ = f"{MAJOR}.{MINOR}.{PATCH}"\n')
VERSION_NEW = VERSION_OLD.replace("PATCH = 40", "PATCH = 41").replace("a" * 40, "b" * 40)


def write_tree(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def installed_tree(root: Path, *, revision: str = RUNNING, files: dict[str, str] | None = None) -> Path:
    """A flat installed tree: its build marker names the running revision."""
    write_tree(root, files or {"src/app.py": "print(1)\n", "docs/a.md": "old\n"})
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / ".smoothcast-build").write_text(revision, encoding="utf-8")
    return root


def stage_tree(stage_root: Path, files: dict[str, str], *, commit: str = CANDIDATE) -> Path:
    stage = stage_root / commit[:12]
    write_tree(stage, files)
    stage_root.mkdir(parents=True, exist_ok=True)
    (stage_root / "staged.json").write_text(json.dumps({"commit": commit}), encoding="utf-8")
    return stage


# --- scope_for_stage ---------------------------------------------------------

def test_scope_none_for_docs_tests_and_an_identity_version_bump(tmp_path):
    installed = installed_tree(tmp_path / "app", files={
        "src/version.py": VERSION_OLD, "src/app.py": "print(1)\n", "docs/a.md": "old\n",
        "tests/t.py": "old\n", "README.md": "same\n"})
    stage = stage_tree(tmp_path / "staged", {
        "src/version.py": VERSION_NEW, "src/app.py": "print(1)\n", "docs/a.md": "new\n",
        "tests/t.py": "new\n", "README.md": "same\n"}, commit=CANDIDATE)
    verdict = A.scope_for_stage(installed, stage)
    assert verdict["scope"] == "none"
    assert verdict["reason"] == "non_loaded_only"
    assert verdict["scope_for"] == CANDIDATE
    assert verdict["scope_against"] == RUNNING
    assert verdict["core_paths"] == []


def test_executable_allocation_still_requires_restart_scope(tmp_path):
    installed = installed_tree(tmp_path / "app", files={"src/version.py": VERSION_OLD})
    stage = stage_tree(tmp_path / "staged", {
        "src/version.py": VERSION_NEW.replace('"' + "b" * 40 + '"', '"b" * 40')})
    verdict = A.scope_for_stage(installed, stage)
    assert verdict["scope"] == "core"
    assert "src/version.py" in verdict["core_paths"]


def test_scope_core_when_a_source_file_changes(tmp_path):
    installed = installed_tree(tmp_path / "app", files={"src/app.py": "print(1)\n"})
    stage = stage_tree(tmp_path / "staged", {"src/app.py": "print(2)\n"})
    verdict = A.scope_for_stage(installed, stage)
    assert verdict["scope"] == "core"
    assert "src/app.py" in verdict["core_paths"]


def test_scope_no_baseline_without_a_running_revision(tmp_path):
    installed = tmp_path / "app"
    (installed / "src").mkdir(parents=True)
    (installed / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
    stage = stage_tree(tmp_path / "staged", {"src/app.py": "print(1)\n"})
    assert A.scope_for_stage(installed, stage)["reason"] == "no_baseline"


def test_scope_symlink_or_special_file_fails_safe(tmp_path):
    installed = installed_tree(tmp_path / "app")
    (installed / "src" / "link.py").symlink_to(installed / "src" / "app.py")
    stage = stage_tree(tmp_path / "staged", {"src/app.py": "print(1)\n"})
    assert A.scope_for_stage(installed, stage)["reason"] == "unreadable_running_tree"

    clean = installed_tree(tmp_path / "clean")
    stage = stage_tree(tmp_path / "staged2", {"src/app.py": "print(1)\n"})
    (stage / "src" / "link.py").symlink_to(stage / "src" / "app.py")
    assert A.scope_for_stage(clean, stage)["reason"] == "unreadable_stage"


def test_scope_oversized_tree_fails_safe(tmp_path, monkeypatch):
    installed = installed_tree(tmp_path / "app", files={"src/a.py": "1\n", "src/b.py": "2\n"})
    stage = stage_tree(tmp_path / "staged", {"src/a.py": "1\n", "src/b.py": "2\n"})
    monkeypatch.setattr(mg, "MAX_FILES", 1)
    assert A.scope_for_stage(installed, stage)["reason"] == "oversized"


# --- record_scope ------------------------------------------------------------

def test_record_scope_preserves_fields_is_bounded_and_owner_only(tmp_path):
    stage_root = tmp_path / "staged"
    stage_root.mkdir()
    (stage_root / CANDIDATE[:12]).mkdir()
    (stage_root / "staged.json").write_text(json.dumps(
        {"commit": CANDIDATE, "qualified": True, "checked_at": 123}), encoding="utf-8")
    verdict = {"scope": "core", "reason": "loaded_path_changed", "total_changed": 5000,
               "core_paths": [f"src/f{i}.py" for i in range(5000)],
               "scope_for": CANDIDATE, "scope_against": RUNNING}
    A.record_scope(stage_root, CANDIDATE, verdict)
    data = json.loads((stage_root / "staged.json").read_text(encoding="utf-8"))
    assert data["commit"] == CANDIDATE and data["qualified"] is True and data["checked_at"] == 123
    scope = data["restart_scope"]
    assert scope["scope"] == "core" and scope["truncated"] is True
    assert len(scope["core_paths"]) == 20 and all(len(p) <= 200 for p in scope["core_paths"])
    assert len((stage_root / "staged.json").read_text(encoding="utf-8")) < 8000
    if os.name != "nt":
        assert (stage_root / "staged.json").stat().st_mode & 0o777 == 0o600


def test_record_scope_rejects_a_different_commit(tmp_path):
    stage_root = tmp_path / "staged"
    stage_root.mkdir()
    (stage_root / "staged.json").write_text(json.dumps({"commit": CANDIDATE}), encoding="utf-8")
    A.record_scope(stage_root, "d" * 40, {"scope": "core"})
    assert "restart_scope" not in json.loads((stage_root / "staged.json").read_text(encoding="utf-8"))


def test_record_stage_scope_skips_recomputation_for_the_same_baseline(tmp_path, monkeypatch):
    installed = installed_tree(tmp_path / "app")
    stage_root = tmp_path / "staged"
    stage = stage_tree(stage_root, {"src/a.py": "1\n"})
    calls = []
    real = A.scope_for_stage

    def counting(inst, stg):
        calls.append(stg)
        return real(inst, stg)

    monkeypatch.setattr(A, "scope_for_stage", counting)
    A._record_stage_scope(stage_root, CANDIDATE, stage, installed)
    A._record_stage_scope(stage_root, CANDIDATE, stage, installed)
    assert len(calls) == 1


# --- read side ---------------------------------------------------------------

def _facts(tmp_path, scope_json):
    stage_root = tmp_path / "staged"
    (stage_root / CANDIDATE[:12]).mkdir(parents=True)
    (stage_root / "staged.json").write_text(json.dumps(
        {"commit": CANDIDATE, "qualified": True, "restart_scope": scope_json}), encoding="utf-8")
    root = tmp_path / "app"
    root.mkdir()
    return uf.facts_for_preferences({}, root=root, stage_root=stage_root)


def test_facts_expose_a_valid_scope(tmp_path):
    facts = _facts(tmp_path, {"scope": "none"})
    assert facts.staged_commit == CANDIDATE
    assert facts.restart_scope == "none"
    facts = _facts(tmp_path / "core", {"scope": "core"})
    assert facts.restart_scope == "core"


@pytest.mark.parametrize("scope_json", [
    None, "none", 5, [], {"scope": "service"}, {"scope": None}, {"scope": ["none"]},
    {"scope": "none", "core_paths": "not-a-list"},
])
def test_facts_never_raise_on_hostile_scope(tmp_path, scope_json):
    facts = _facts(tmp_path, scope_json)
    assert facts.restart_scope in ("none", "core", None)


def test_facts_absent_scope_is_unknown(tmp_path):
    stage_root = tmp_path / "staged"
    (stage_root / CANDIDATE[:12]).mkdir(parents=True)
    (stage_root / "staged.json").write_text(json.dumps({"commit": CANDIDATE}), encoding="utf-8")
    root = tmp_path / "app"
    root.mkdir()
    facts = uf.facts_for_preferences({}, root=root, stage_root=stage_root)
    assert facts.restart_scope is None


def test_facts_corrupt_marker_is_unknown_not_a_crash(tmp_path):
    stage_root = tmp_path / "staged"
    stage_root.mkdir()
    (stage_root / "staged.json").write_text("{not json", encoding="utf-8")
    root = tmp_path / "app"
    root.mkdir()
    facts = uf.facts_for_preferences({}, root=root, stage_root=stage_root)
    assert facts.restart_scope is None and facts.staged_commit is None


def test_updatefacts_field_defaults_to_none():
    assert us.UpdateFacts().restart_scope is None


# --- no behaviour change -----------------------------------------------------

def test_decide_flip_is_unaffected_by_scope_recording():
    good = dict(installed=True, enabled=True, running_commit=RUNNING, staged_commit=CANDIDATE,
                primaries=1, playback=False, handoff_ok=False, transfers=False, qualified=True)
    assert A.decide_flip(**good)[0] == "wait"   # #2438: a running GUI waits for the user


def test_run_once_action_is_independent_of_scope_recording(tmp_path):
    stage = tmp_path / "stage" / CANDIDATE[:12]
    stage.mkdir(parents=True)
    common = dict(stage_root=tmp_path / "staged",
                  facts=lambda _i: {"running_commit": RUNNING, "primaries": 0},
                  tip_fn=lambda: CANDIDATE, stage_fn=lambda _r, _t: stage,
                  flip=lambda *_a: True, apply=lambda *_a: True, log=lambda *_a: None)
    without = A.run_once(tmp_path, **common)
    with_scope = A.run_once(tmp_path, scope_fn=lambda _s, _t: None, **common)
    assert without == with_scope
