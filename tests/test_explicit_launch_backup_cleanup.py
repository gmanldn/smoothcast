"""A runtime backup folder is never left behind by a failed setup step (#6427)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import explicit_launch  # noqa: E402


def _install(tmp_path):
    root = tmp_path / "install"
    (root / ".venv").mkdir(parents=True)
    (root / ".venv" / "old").write_text("old", encoding="utf-8")
    return root


def _backups(tmp_path):
    return [p.name for p in tmp_path.iterdir() if p.name.startswith(explicit_launch.BACKUP_PREFIX)]


def test_owner_marker_failure_removes_the_backup_folder(tmp_path, monkeypatch):
    root = _install(tmp_path)
    real = Path.write_text

    def full(self, *a, **k):
        if self.name == explicit_launch.BACKUP_OWNER:
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError):
        with explicit_launch._clean_runtime(root, True):
            pytest.fail("the body must not run")
    assert _backups(tmp_path) == []
    assert (root / ".venv" / "old").read_text(encoding="utf-8") == "old"


def test_rename_failure_removes_the_backup_folder_and_keeps_runtime(tmp_path, monkeypatch):
    root = _install(tmp_path)
    real = Path.rename

    def denied(self, target):
        if self.name == ".venv":
            raise PermissionError(13, "denied")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", denied)
    with pytest.raises(PermissionError):
        with explicit_launch._clean_runtime(root, True):
            pytest.fail("the body must not run")
    assert _backups(tmp_path) == []
    assert (root / ".venv" / "old").exists()
