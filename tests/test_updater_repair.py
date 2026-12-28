"""Cold-start updater repair must not depend on a newer staged build."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "setup"))
import updater_repair as ur  # noqa: E402
import installed_update  # noqa: E402

pytestmark = pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="POSIX secure recovery")
SHA = "d" * 40


# Linux-only path: installed_update.refresh runs the updater only where /proc exists.
LINUX_PROC = pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(),
                                reason="Linux-only /proc update path")


@pytest.fixture
def world(tmp_path):
    installed = tmp_path / "installed"
    (installed / "setup").mkdir(parents=True)
    (installed / "src").mkdir()
    marker = installed / "src/.smoothcast-build"
    marker.write_text(f"{SHA}\n2026-12-03 100000\n")
    (installed / "src/version.py").write_text("PATCH = 10\n")
    target = installed / ur.UPDATER
    target.write_text("def broken(:\n")
    release = installed / "releases" / SHA
    source = release / ur.UPDATER
    source.parent.mkdir(parents=True)
    data = b"def updater():\n    return 1\n"
    source.write_bytes(data)
    (release / "stage-manifest.json").write_text(json.dumps({
        "commit": SHA, "files": {ur.UPDATER.as_posix(): {
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}}}))
    return installed, target, source


def test_repair_missing_or_broken_same_revision(world):
    installed, target, source = world
    for missing in (False, True):
        if missing:
            target.unlink()
        assert "repaired from" in ur.repair(installed)
        assert target.read_bytes() == source.read_bytes()
        assert (installed / "src/version.py").read_text() == "PATCH = 10\n"
        assert (installed / "src/.smoothcast-build").read_text().startswith(SHA)


def test_healthy_updater_never_replaced(world):
    installed, target, _ = world
    target.write_text("x = 2\n")
    assert ur.repair(installed) is None
    assert target.read_text() == "x = 2\n"


def test_corrupted_recovery_copy_refused(world):
    installed, target, source = world
    source.write_text("x = 3\n")
    before = target.read_bytes()
    assert "refused" in ur.repair(installed)
    assert target.read_bytes() == before


def test_newer_release_cannot_replace_flat_updater(world):
    installed, target, source = world
    release = source.parents[1]
    release.rename(release.parent / ("e" * 40))
    before = target.read_bytes()
    assert "no same-revision recovery copy" in ur.repair(installed)
    assert target.read_bytes() == before


def test_symlinked_updater_refused(world):
    installed, target, source = world
    target.unlink()
    target.symlink_to(source)
    assert "refused" in ur.repair(installed)
    assert target.is_symlink()


@LINUX_PROC
def test_launcher_repairs_before_spawn(world, monkeypatch, tmp_path):
    installed, target, source = world
    python = installed / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    class Done:
        def wait(self, timeout=None):
            return 0

    def spawn(argv, env, *, installed):
        assert installed == target.parent.parent
        assert target.read_bytes() == source.read_bytes()
        return Done()

    monkeypatch.setattr(installed_update, "_spawn", spawn)
    assert installed_update.refresh(installed, "linux", lambda: []) == 0
    assert installed_update.status_path().is_file()
