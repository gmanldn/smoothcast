"""A staged generation stays bytecode-free so its launcher can still boot it (#1878)."""
from __future__ import annotations

from pathlib import Path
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
    assert sys.pycache_prefix == str(cache_root / "bytecode" / SHA)
    assert (cache_root / "bytecode" / SHA).is_dir()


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
    assert sys.pycache_prefix == str(tmp_path / "cache" / "bytecode" / SHA)
