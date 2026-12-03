"""The launcher replaces a stale or broken installed updater from a verified staged tree (#3003)."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "setup"))
sys.path.insert(0, str(REPO / "src"))
import install_location  # noqa: E402
import updater_repair as ur  # noqa: E402

SHA = "d" * 40


def _bump(tree: Path, patch: int) -> None:
    path = tree / "src" / "version.py"
    path.write_text(re.sub(r"(?m)^PATCH\s*=\s*\d+", f"PATCH = {patch}", path.read_text()))


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("template")
    for rel, raw in ur.closure(REPO).items():   # just what the updater needs: small and fast
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(raw)
    return root


@pytest.fixture
def world(template, tmp_path):
    installed, stage_root = tmp_path / "installed", tmp_path / "staged"
    stage = stage_root / SHA[:12]
    for target in (installed, stage):
        shutil.copytree(template, target)
    (stage / "src" / ".smoothcast-build").write_text(f"{SHA}\n2026-12-03 100000\n")
    _bump(installed, 10)
    _bump(stage, 20)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(installed / "setup"), str(installed / "src")))}
    return installed, stage_root, stage, env


def _go(world):
    installed, stage_root, _stage, env = world
    return ur.repair(installed, stage_root, Path(sys.executable), env)


def _same(installed, stage, rel="setup/auto_update.py"):
    return (installed / rel).read_bytes() == (stage / rel).read_bytes()


def test_closure_covers_the_updaters_local_imports(world):
    files = ur.closure(world[2])
    assert {"setup/auto_update.py", "setup/managed_fetch.py", "setup/managed_activation.py",
            "setup/install_location.py", "src/version.py", "src/paths.py"} <= set(files)


def test_broken_installed_updater_is_repaired_from_the_staged_tree(world):
    installed, _root, stage, _env = world
    (installed / "setup/auto_update.py").write_text("def broken(:\n")
    reason = _go(world)
    assert reason == f"installed updater repaired from staged build {SHA[:12]}"
    assert _same(installed, stage) and _same(installed, stage, "src/version.py")
    assert (installed / ur.BACKUP_DIR / "setup/auto_update.py").read_text() == "def broken(:\n"


def test_old_but_working_updater_is_replaced_when_the_staged_tree_is_newer(world):
    installed, _root, stage, _env = world
    (installed / "setup/managed_fetch.py").write_text(
        (installed / "setup/managed_fetch.py").read_text() + "\n# old\n")
    assert "repaired from" in _go(world)
    assert _same(installed, stage, "setup/managed_fetch.py")


def test_healthy_updater_at_the_same_or_newer_version_is_untouched(world):
    installed, _root, stage, _env = world
    _bump(installed, 20)
    extra = installed / "setup/managed_fetch.py"
    extra.write_text(extra.read_text() + "\n# local\n")
    before = extra.read_bytes()
    assert _go(world) is None and extra.read_bytes() == before
    _bump(installed, 99)   # newer than the staged tree: never downgrade
    assert _go(world) is None and extra.read_bytes() == before


def test_unparsable_staged_module_is_caught_by_the_self_check_and_rolled_back(world):
    installed, _root, stage, _env = world
    (stage / "setup/managed_probe.py").write_text("def x(:\n")
    (stage / "setup/managed_fetch.py").write_text("import managed_probe\n")
    before = (installed / "setup/managed_fetch.py").read_bytes()
    assert "rolled back" in _go(world)
    assert (installed / "setup/managed_fetch.py").read_bytes() == before


def test_staged_tree_that_breaks_the_updater_is_rolled_back(world):
    installed, _root, stage, _env = world
    (stage / "setup/managed_fetch.py").write_text("raise RuntimeError('bad build')\n")
    before = {rel: (installed / rel).read_bytes() for rel in ur.closure(installed)}
    reason = _go(world)
    assert "rolled back" in reason
    assert {rel: (installed / rel).read_bytes() for rel in before} == before


def test_no_staged_tree_leaves_install_alone_and_names_the_reason(world):
    installed, stage_root, stage, _env = world
    shutil.rmtree(stage)
    assert _go(world) is None   # healthy: nothing to do
    (installed / "setup/auto_update.py").write_text("def broken(:\n")
    assert "no staged build" in _go(world)
    assert (installed / "setup/auto_update.py").read_text() == "def broken(:\n"


@pytest.mark.parametrize("damage", ["marker_mismatch", "marker_missing", "symlinked_module",
                                    "oversized_module", "bad_dir_name"])
def test_unverified_or_unsafe_staged_trees_are_never_used(world, damage):
    installed, stage_root, stage, _env = world
    (installed / "setup/auto_update.py").write_text("def broken(:\n")
    if damage == "marker_mismatch":
        (stage / "src/.smoothcast-build").write_text("e" * 40 + "\nx\n")
    elif damage == "marker_missing":
        (stage / "src/.smoothcast-build").unlink()
    elif damage == "symlinked_module":
        target = stage / "setup/managed_probe.py"
        target.rename(stage / "elsewhere.py")
        target.symlink_to(stage / "elsewhere.py")
    elif damage == "oversized_module":
        (stage / "setup/managed_probe.py").write_bytes(b"#" * (ur.MAX_FILE_BYTES + 1))
    else:
        stage.rename(stage_root / "not-a-sha")
    reason = _go(world)
    assert reason and "repaired from" not in reason
    assert (installed / "setup/auto_update.py").read_text() == "def broken(:\n"


def test_busy_install_skips_the_repair(world, monkeypatch):
    installed = world[0]
    (installed / "setup/auto_update.py").write_text("def broken(:\n")

    def busy(_root):
        raise install_location.InstallBusy("busy")

    monkeypatch.setattr(install_location, "update_lock", busy)
    assert _go(world) is None
    assert (installed / "setup/auto_update.py").read_text() == "def broken(:\n"


def test_refresh_repairs_before_running_the_installed_updater(world, monkeypatch, tmp_path):
    import installed_update
    installed, stage_root, stage, _env = world
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    shutil.copytree(stage_root, tmp_path / "cache" / "cast-control" / ur.STAGED_DIR)
    (installed / "setup/auto_update.py").write_text("def broken(:\n")
    venv = installed / ".venv/bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(sys.executable)
    order = []

    class Done:
        def wait(self, timeout=None):
            order.append(_same(installed, stage))   # repaired by the time the updater starts
            return 0

    monkeypatch.setattr(installed_update, "_spawn", lambda argv, env: Done())
    monkeypatch.setattr(installed_update, "STATUS_NAME", "boot-update-status.json")
    assert installed_update.refresh(installed, "linux", lambda: []) == 0
    assert order == [True]
