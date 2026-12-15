"""Fast oracle authorization checks and a real isolated Git object comparison."""
import subprocess
from pathlib import Path

import pytest

from scripts.ci import visual_approval as guard


@pytest.mark.unit
def test_unchanged_oracle_needs_no_approval():
    assert guard.refusal("") is None


@pytest.mark.unit
def test_approval_is_exact_and_cannot_be_reused_for_different_delta():
    delta = "old -> new"
    token = guard.digest(delta)
    assert guard.refusal(delta) is not None
    assert guard.refusal(delta, token) is None
    assert guard.refusal(delta + " changed", token) is not None
    assert guard.refusal(delta, "*") is not None
    assert guard.refusal(delta, token + " invalid") is not None
    assert guard.refusal(delta, "a" * 64 + " " + token) is None


@pytest.mark.unit
@pytest.mark.parametrize("path", ["tests/visual_contract.json", "tests/visual_baselines/approval.json",
                                  "tests/visual_baselines/nested/a.png", "scripts/visual_gallery.py",
                                  "scripts/visual_audio_reference.py", "scripts/visual_baseline_integrity.py",
                                  "src/visual_diff.py", "scripts/visual_diff.py", "scripts/ci/visual_approval.py"])
def test_path_is_protected(path):
    assert any(path == p or (p.endswith("/") and path.startswith(p)) for p in guard.PROTECTED)


def test_git_object_guard_rejects_joint_replacement_and_total_deletion(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    def put(path, text):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit():
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Fixture")
    put("tests/visual_contract.json", "approved")
    put("tests/visual_baselines/approval.json", "old manifest")
    put("tests/visual_baselines/a.png", "old image")
    put("src/ui.py", "old implementation")
    base = commit()
    put("src/ui.py", "new implementation")
    ordinary = commit()
    assert guard.protected_delta(git, base, ordinary) == ""
    put("tests/visual_baselines/approval.json", "new manifest")
    put("tests/visual_baselines/a.png", "new image")
    replacement = commit()
    delta = guard.protected_delta(git, ordinary, replacement)
    assert "approval.json" in delta and "a.png" in delta
    assert guard.refusal(delta) is not None
    assert guard.refusal(delta, guard.digest(delta)) is None
    put("tests/visual_contract.json", "pending_review")
    for name in ("approval.json", "a.png"):
        (tmp_path / "tests/visual_baselines" / name).unlink()
    deleted = commit()
    deletion = guard.protected_delta(git, replacement, deleted)
    assert "visual_contract.json" in deletion and "a.png" in deletion
    assert guard.refusal(deletion, guard.digest(delta)) is not None
