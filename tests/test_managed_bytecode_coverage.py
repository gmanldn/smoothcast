"""Extra branch coverage for managed_bytecode: error paths and path-shape boundaries (#1883)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import managed_bytecode as mb

SHA = "0123456789abcdef" * 2 + "01234567"      # 40 hex chars


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "install" / "releases" / SHA
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("#\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("commit", ["a" * 39, "a" * 41, "A" * 40, "g" * 40, "", "a" * 39 + "-"])
def test_release_root_rejects_wrong_length_or_alphabet(tmp_path, commit):
    app = tmp_path / "releases" / commit / "src" / "app.py"
    assert mb.release_root(app) is None


def test_release_root_requires_releases_parent_and_depth(tmp_path):
    assert mb.release_root(tmp_path / "other" / SHA / "src" / "app.py") is None
    assert mb.release_root(tmp_path / "releases" / SHA / "app.py") is None      # one level too shallow
    assert mb.release_root(tmp_path / "releases" / SHA / "src" / "x" / "app.py") is None
    assert mb.release_root("app.py") is None


def test_release_root_accepts_str_and_relative_resolution(release, monkeypatch):
    assert mb.release_root(str(release / "src" / "app.py")) == release.resolve()
    monkeypatch.chdir(release / "src")
    assert mb.release_root("app.py") == release.resolve()


def test_release_root_survives_resolve_errors(monkeypatch):
    def boom(self, *a, **k):
        raise OSError("loop")
    monkeypatch.setattr(mb.Path, "resolve", boom)
    assert mb.release_root("anything") is None
    monkeypatch.setattr(mb.Path, "resolve", lambda self, *a, **k: (_ for _ in ()).throw(ValueError("nul")))
    assert mb.release_root("anything") is None


def test_prune_counts_pyc_and_pyo_and_keeps_foreign_files(release):
    cache = release / "src" / mb.CACHE_DIR
    cache.mkdir()
    for name in ("a.cpython-313.pyc", "b.cpython-313.opt-1.pyo", "keep.txt", "c.pyc.bak"):
        (cache / name).write_bytes(b"x")
    assert mb.prune(release) == 2
    assert sorted(p.name for p in cache.iterdir()) == ["c.pyc.bak", "keep.txt"]   # not empty -> dir stays


def test_prune_removes_empty_cache_dir_and_handles_multiple_levels(release):
    for sub in ("src", "src/pkg/deep"):
        d = release / sub / mb.CACHE_DIR
        d.mkdir(parents=True)
        (d / "m.pyc").write_bytes(b"x")
    assert mb.prune(release) == 2
    assert not list(release.rglob(mb.CACHE_DIR))
    assert (release / "src" / "app.py").exists()


def test_prune_ignores_symlinked_cache_dirs_and_file_named_pycache(release, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.pyc").write_bytes(b"x")
    link = release / "src" / mb.CACHE_DIR
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    (release / "plain").mkdir()
    (release / "plain" / mb.CACHE_DIR).write_text("a file, not a dir")
    assert mb.prune(release) == 0
    assert (outside / "x.pyc").exists()
    assert (release / "plain" / mb.CACHE_DIR).is_file()


def test_prune_missing_release_is_zero(tmp_path):
    assert mb.prune(tmp_path / "does-not-exist") == 0


def test_prune_tolerates_listing_and_unlink_failures(release, monkeypatch):
    cache = release / "src" / mb.CACHE_DIR
    cache.mkdir()
    (cache / "a.pyc").write_bytes(b"x")
    (cache / "b.pyc").write_bytes(b"x")
    real_unlink = Path.unlink

    def flaky(self, *a, **k):
        if self.name == "a.pyc":
            raise PermissionError("locked")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", flaky)
    assert mb.prune(release) == 1                     # a.pyc survives, rmdir failure is swallowed
    assert (cache / "a.pyc").exists() and not (cache / "b.pyc").exists()
    monkeypatch.undo()

    def no_list(self):
        raise OSError("denied")

    monkeypatch.setattr(Path, "iterdir", no_list)
    assert mb.prune(release) == 0
    monkeypatch.undo()

    def no_walk(self, pattern):
        raise OSError("denied")

    monkeypatch.setattr(Path, "rglob", no_walk)
    assert mb.prune(release) == 0


@pytest.mark.parametrize("name,ok", [("a" * 40, True), ("A" * 40, False), ("a" * 39, False),
                                     ("g" * 40, False), ("", False)])
def test_is_commit(name, ok):
    assert mb._is_commit(name) is ok


def test_mirror_strips_leading_separators(tmp_path):
    assert mb._mirror(tmp_path, Path("/opt/x/releases")) == tmp_path / "opt/x/releases"
    assert mb._mirror(tmp_path, Path("relative/dir")) == tmp_path / "relative/dir"


def test_mirror_windows_drive_string_handling(tmp_path):
    class Fake:
        def __str__(self):
            return "C:\\Users\\me"
    assert mb._mirror(tmp_path, Fake()) == tmp_path / "Users\\me"
    class Posixish:
        def __str__(self):
            return "x:y"
    assert mb._mirror(tmp_path, Posixish()) == tmp_path / "y"
    class OneChar:
        def __str__(self):
            return "/"
    assert mb._mirror(tmp_path, OneChar()) == tmp_path


def test_redirect_sets_and_creates_prefix(release, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "pycache_prefix", None, raising=False)
    cache = tmp_path / "cache" / "deeper"
    assert mb.redirect(cache, release) is True
    assert sys.pycache_prefix == str(cache / "bytecode") and (cache / "bytecode").is_dir()
    assert mb.redirect(cache, release) is True       # idempotent


def test_redirect_failure_modes_return_false(release, tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(sys, "pycache_prefix", "untouched", raising=False)
    assert mb.redirect(blocker, release) is False     # cannot mkdir below a file
    assert sys.pycache_prefix == "untouched"
    assert mb.redirect("bad\x00path", release) is False


def test_install_flat_does_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "pycache_prefix", "keep", raising=False)
    app = tmp_path / "src" / "app.py"
    assert mb.install(app, tmp_path / "cache") is False
    assert sys.pycache_prefix == "keep" and not (tmp_path / "cache").exists()


def test_install_returns_false_but_still_prunes_when_cache_unusable(release, tmp_path, monkeypatch):
    cache = release / "src" / mb.CACHE_DIR
    cache.mkdir()
    (cache / "m.pyc").write_bytes(b"x")
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    assert mb.install(release / "src" / "app.py", blocker) is False
    assert not cache.exists()


def test_prune_stale_removes_only_missing_generations(release, tmp_path):
    cache_root = tmp_path / "cache"
    prefix = cache_root / "bytecode"
    other_present = "b" * 40
    (release.parent / other_present).mkdir()
    mirrored = mb._mirror(prefix, release.parent)
    gone, legacy = "c" * 40, "d" * 40
    for name in (SHA, other_present, gone):
        (mirrored / name).mkdir(parents=True)
        (mirrored / name / "m.pyc").write_bytes(b"x")
    (mirrored / "not-a-commit").mkdir()
    (prefix / legacy).mkdir(parents=True)
    (prefix / "usr").mkdir()
    assert mb.prune_stale(release / "src" / "app.py", cache_root) == 2
    assert not (mirrored / gone).exists() and not (prefix / legacy).exists()
    assert (mirrored / SHA).exists() and (mirrored / other_present).exists()
    assert (mirrored / "not-a-commit").exists() and (prefix / "usr").exists()
    assert mb.prune_stale(release / "src" / "app.py", cache_root) == 0


def test_prune_stale_skips_files_named_like_commits(release, tmp_path):
    cache_root = tmp_path / "cache"
    prefix = cache_root / "bytecode"
    prefix.mkdir(parents=True)
    (prefix / ("e" * 40)).write_text("file")
    assert mb.prune_stale(release / "src" / "app.py", cache_root) == 0
    assert (prefix / ("e" * 40)).is_file()


def test_prune_stale_without_cache_dir_or_in_flat_install(release, tmp_path):
    assert mb.prune_stale(release / "src" / "app.py", tmp_path / "nothing") == 0
    assert mb.prune_stale(tmp_path / "src" / "app.py", tmp_path / "nothing") == 0


def test_prune_stale_counts_only_directories_that_actually_vanish(release, tmp_path, monkeypatch):
    cache_root = tmp_path / "cache"
    stuck = cache_root / "bytecode" / ("f" * 40)
    stuck.mkdir(parents=True)
    monkeypatch.setattr(mb.shutil, "rmtree", lambda *a, **k: None)
    assert mb.prune_stale(release / "src" / "app.py", cache_root) == 0
    assert stuck.exists()
