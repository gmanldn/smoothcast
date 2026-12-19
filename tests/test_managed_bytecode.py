"""A staged generation stays bytecode-free so its launcher can still boot it (#1878)."""
from __future__ import annotations

from pathlib import Path
import importlib.util
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import managed_bytecode as mb

SHA = "a" * 40


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "install" / "releases" / SHA
    (root / "src").mkdir(parents=True)
    (root / "src" / "cast_control.py").write_text("# app\n", encoding="utf-8")
    return root


def test_release_root_detects_a_staged_generation(release):
    assert mb.release_root(release / "src" / "cast_control.py") == release


@pytest.mark.parametrize("flat", [
    "/opt/SmoothCast/src/cast_control.py",                        # the flat install
    "/srv/releases/not-a-sha/src/cast_control.py",               # wrong name
    "/srv/releases/" + "z" * 40 + "/src/cast_control.py",        # not hexadecimal
    "/srv/releases/" + "a" * 39 + "/src/cast_control.py",        # too short
])
def test_release_root_ignores_anything_that_is_not_a_generation(flat):
    assert mb.release_root(flat) is None


def test_prune_removes_nested_caches_and_keeps_every_other_file(release):
    cache = release / "setup" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "auto_update.cpython-313.pyc").write_bytes(b"\x00compiled")
    (cache / "note.txt").write_bytes(b"keep")
    assert mb.prune(release) == 1
    assert not (cache / "auto_update.cpython-313.pyc").exists()
    assert (cache / "note.txt").read_bytes() == b"keep"
    assert (release / "src" / "cast_control.py").is_file()
    assert mb.prune(release) == 0                 # idempotent


def test_redirect_moves_the_cache_out_of_the_release(release, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "pycache_prefix", None, raising=False)
    cache_root = tmp_path / "cache"
    assert mb.redirect(cache_root, release) is True
    assert sys.pycache_prefix == str(cache_root / "bytecode")     # shared by every generation (#2352)
    assert (cache_root / "bytecode").is_dir()


def test_redirect_reports_an_unusable_cache_location(release, tmp_path, monkeypatch):
    blocker = tmp_path / "cache"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(sys, "pycache_prefix", None, raising=False)
    assert mb.redirect(blocker, release) is False
    assert sys.pycache_prefix is None


def test_flat_install_keeps_ordinary_bytecode_behaviour(tmp_path, monkeypatch):
    flat = tmp_path / "flat" / "src"
    flat.mkdir(parents=True)
    (flat / "cast_control.py").write_text("# app\n", encoding="utf-8")
    monkeypatch.setattr(sys, "pycache_prefix", None, raising=False)
    assert mb.install(flat / "cast_control.py", tmp_path / "cache") is False
    assert sys.pycache_prefix is None


def test_install_prunes_then_redirects_for_a_staged_generation(release, tmp_path, monkeypatch):
    cache = release / "src" / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "cast_control.cpython-313.pyc").write_bytes(b"\x00compiled")
    monkeypatch.setattr(sys, "pycache_prefix", None, raising=False)
    assert mb.install(release / "src" / "cast_control.py", tmp_path / "cache") is True
    assert not cache.exists()
    assert sys.pycache_prefix == str(tmp_path / "cache" / "bytecode")


# -- one shared prefix, stale generations pruned (#2352) ----------------------

OTHER, GONE, LEGACY = "b" * 40, "c" * 40, "d" * 40


def _pyc(directory: Path, name: str = "mod.cpython-313.pyc") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"\x00compiled")
    return path


def test_shared_prefix_namespaces_app_bytecode_and_shares_system_bytecode(
        release, tmp_path, monkeypatch):
    cache_root = tmp_path / "cache"
    monkeypatch.setattr(sys, "pycache_prefix", None, raising=False)
    assert mb.redirect(cache_root, release)
    app = Path(importlib.util.cache_from_source(str(release / "src" / "cast_control.py")))
    other = release.parent / OTHER / "src" / "cast_control.py"
    other_app = Path(importlib.util.cache_from_source(str(other)))
    system = Path(importlib.util.cache_from_source("/usr/lib/python3/os.py"))
    prefix = cache_root / "bytecode"
    assert app.is_relative_to(mb._mirror(prefix, release))
    assert app != other_app                          # generations never share app bytecode
    assert system.is_relative_to(prefix)
    assert not system.is_relative_to(mb._mirror(prefix, release))   # reused across generations


def test_prune_stale_removes_gone_and_legacy_generations_only(release, tmp_path):
    cache_root = tmp_path / "cache"
    prefix = cache_root / "bytecode"
    (release.parent / OTHER / "src").mkdir(parents=True)          # still installed (e.g. rollback)
    mirrored = mb._mirror(prefix, release.parent)
    running = _pyc(mirrored / SHA / "src")
    kept = _pyc(mirrored / OTHER / "src")
    gone = _pyc(mirrored / GONE / "src")
    legacy = _pyc(prefix / LEGACY / "src")
    shared = _pyc(prefix / "usr" / "lib" / "python3")
    odd = _pyc(mirrored / "not-a-commit")

    assert mb.prune_stale(release / "src" / "cast_control.py", cache_root) == 2
    assert not gone.exists() and not legacy.exists()
    assert running.exists() and kept.exists() and shared.exists() and odd.exists()
    assert mb.prune_stale(release / "src" / "cast_control.py", cache_root) == 0   # idempotent


def test_prune_stale_never_follows_a_symlinked_generation(release, tmp_path):
    cache_root = tmp_path / "cache"
    outside = _pyc(tmp_path / "elsewhere")
    mirrored = mb._mirror(cache_root / "bytecode", release.parent)
    mirrored.mkdir(parents=True)
    (mirrored / GONE).symlink_to(outside.parent, target_is_directory=True)
    assert mb.prune_stale(release / "src" / "cast_control.py", cache_root) == 0
    assert outside.exists()


def test_prune_stale_is_a_noop_for_a_flat_install_and_a_missing_cache(release, tmp_path):
    flat = tmp_path / "flat" / "src"
    flat.mkdir(parents=True)
    legacy = _pyc(tmp_path / "cache" / "bytecode" / LEGACY)
    assert mb.prune_stale(flat / "cast_control.py", tmp_path / "cache") == 0
    assert legacy.exists()
    assert mb.prune_stale(release / "src" / "cast_control.py", tmp_path / "absent") == 0


def test_release_root_tolerates_unresolvable_paths(tmp_path):
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert mb.release_root(loop / "src" / "cast_control.py") is None
    assert mb.release_root("bad\x00path") is None
