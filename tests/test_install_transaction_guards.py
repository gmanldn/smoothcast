"""Mutation-audit guards for the install_location transaction, rollback, legacy-wrapper and pointer code.

Guard only: no product behaviour changes. POSIX-oriented: lock, symlink and
uid checks use os.O_NOFOLLOW/flock/getuid; the Windows branches are not run here.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import install_location as il

posix_only = pytest.mark.skipif(
    os.name == "nt" or not hasattr(os, "O_NOFOLLOW"), reason="POSIX lock/link semantics")


def _source(tmp_path, name="source"):
    src = tmp_path / name
    (src / "src").mkdir(parents=True)
    (src / "src" / "app.py").write_text("print('hi')\n")
    (src / "setup").mkdir()
    (src / "setup" / "bootstrap.py").write_text("# bootstrap\n")
    (src / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
    return src


def _install(source, destination):
    with il.installed_sources(source, destination):
        pass


# ---- boot-service fence and idle waiting -------------------------------------

@posix_only
def test_a_dangling_boot_service_marker_still_fences_maintenance(tmp_path):
    (tmp_path / il.BOOT_SERVICE_MARKER).symlink_to(tmp_path / "missing")
    assert il.boot_service_registered(tmp_path) is True


@posix_only
def test_a_dangling_symlink_in_place_of_a_lock_fails_the_idle_check(tmp_path):
    (il._lock_path(tmp_path / "install")).symlink_to(tmp_path / "missing")
    with pytest.raises(OSError, match="Refusing linked installation lock"):
        il.check_install_idle(tmp_path / "install")


@posix_only
@pytest.mark.parametrize("allow_update", [False, True])
def test_a_linked_provisioning_lock_fails_idle_check(tmp_path, allow_update):
    destination = tmp_path / "install"
    source = il._lock_path(destination)
    path = source.with_name(source.name + ".provisioning")
    path.symlink_to(tmp_path / "missing")
    with pytest.raises(OSError, match="Refusing linked installation lock"):
        il.check_install_idle(destination, allow_update=allow_update)
    assert path.is_symlink()


def test_the_final_wait_is_clamped_to_the_time_remaining(tmp_path):
    state = {"t": 0.0, "sleeps": []}

    def sleep(seconds):
        state["sleeps"].append(seconds)
        state["t"] += seconds

    with il._transaction_lock(tmp_path / "install"):
        with pytest.raises(il.InstallBusy):
            il.wait_install_idle(tmp_path / "install", timeout=1.0, poll_interval=10.0,
                                 sleep=sleep, clock=lambda: state["t"])
    assert state["sleeps"] == [1.0]


# ---- installed_sources transaction -------------------------------------------

def _existing_install(tmp_path, name="install"):
    target = tmp_path / name
    (target / "setup").mkdir(parents=True)
    (target / "setup" / "bootstrap.py").write_text("# old\n")
    (target / "pyproject.toml").write_text('[project]\nname = "smoothcast"\n')
    return target


def _backups(parent):
    return [p for p in parent.iterdir() if p.name.startswith(".smoothcast-install-backup-")]


def test_a_foreign_directory_is_refused_before_anything_is_copied(tmp_path):
    destination = tmp_path / "install"
    destination.mkdir()
    (destination / "notes.txt").write_text("user")
    with pytest.raises(ValueError):
        _install(_source(tmp_path), destination)
    assert sorted(p.name for p in destination.iterdir()) == ["notes.txt"]
    assert _backups(tmp_path) == []


@posix_only
def test_a_symlinked_destination_is_refused_before_any_lock_is_taken(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="symbolic link"):
        _install(_source(tmp_path), link)
    assert [p for p in tmp_path.iterdir() if p.name.endswith(".lock")] == []


@posix_only
def test_a_symlinked_managed_target_is_refused_and_left_alone(tmp_path):
    destination = _existing_install(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (destination / "src").symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic-link installation destination: src"):
        _install(_source(tmp_path), destination)
    assert (destination / "src").is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"


_WRAPPER = '"""Compatibility entry point."""\nfrom sc import main\n'


def _retired(tmp_path, build):
    destination = _existing_install(tmp_path)
    build(destination)
    with il.installed_sources(_source(tmp_path), destination):
        inside = (destination / "smoothcast").exists() or (destination / "smoothcast").is_symlink()
    return inside


def test_the_known_legacy_wrapper_is_retired_during_the_transaction(tmp_path):
    assert _retired(tmp_path, lambda d: (d / "smoothcast").write_text(_WRAPPER)) is False


@posix_only
def test_a_symlinked_legacy_wrapper_is_left_in_place(tmp_path):
    def build(d):
        real = d.parent / "real-wrapper"
        real.write_text(_WRAPPER)
        (d / "smoothcast").symlink_to(real)

    assert _retired(tmp_path, build) is True


def test_an_oversized_legacy_wrapper_is_left_in_place(tmp_path):
    assert _retired(tmp_path, lambda d: (d / "smoothcast").write_text(_WRAPPER + "#" * 5000)) is True


def test_a_wrapper_without_the_compatibility_banner_is_left_in_place(tmp_path):
    assert _retired(tmp_path, lambda d: (d / "smoothcast").write_text("from sc import main\n")) is True


def test_a_wrapper_without_the_entry_import_is_left_in_place(tmp_path):
    assert _retired(
        tmp_path, lambda d: (d / "smoothcast").write_text('"""Compatibility entry point."""\n')) is True


def test_a_successful_transaction_discards_its_backup(tmp_path):
    destination = _existing_install(tmp_path)
    with il.installed_sources(_source(tmp_path), destination):
        assert len(_backups(tmp_path)) == 1
    assert _backups(tmp_path) == []


def test_a_failed_transaction_restores_the_old_sources_and_discards_its_backup(tmp_path):
    destination = _existing_install(tmp_path)
    with pytest.raises(RuntimeError):
        with il.installed_sources(_source(tmp_path), destination):
            raise RuntimeError("setup failed")
    _f = (destination / "setup" / "bootstrap.py")
    _got = _f.read_text()
    assert _got == "# old\n"
    assert not (destination / "src").exists()
    assert _backups(tmp_path) == []


def test_a_failed_first_install_removes_everything_it_created(tmp_path):
    destination = tmp_path / "install"
    with pytest.raises(RuntimeError):
        with il.installed_sources(_source(tmp_path), destination):
            raise RuntimeError("setup failed")
    assert not destination.exists()
    assert _backups(tmp_path) == []


def test_a_rolled_back_empty_existing_directory_is_kept(tmp_path):
    destination = tmp_path / "install"
    destination.mkdir()
    with pytest.raises(RuntimeError):
        with il.installed_sources(_source(tmp_path), destination):
            raise RuntimeError("setup failed")
    assert destination.is_dir()


def test_files_created_during_a_failed_first_install_are_never_erased(tmp_path):
    destination = tmp_path / "install"
    with pytest.raises(RuntimeError, match="setup failed"):
        with il.installed_sources(_source(tmp_path), destination):
            (destination / "user.txt").write_text("keep")
            raise RuntimeError("setup failed")
    assert (destination / "user.txt").read_text() == "keep"


@posix_only
def test_rollback_unlinks_a_symlink_that_replaced_a_copied_directory(tmp_path):
    destination = _existing_install(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    with pytest.raises(RuntimeError, match="setup failed"):
        with il.installed_sources(_source(tmp_path), destination):
            import shutil
            shutil.rmtree(destination / "src")
            (destination / "src").symlink_to(outside)
            raise RuntimeError("setup failed")
    assert not (destination / "src").is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"


def test_an_incomplete_rollback_keeps_the_recovery_files(tmp_path, monkeypatch):
    destination = _existing_install(tmp_path)
    (destination / "src").mkdir()
    (destination / "src" / "old.py").write_text("old\n")
    real = il.shutil.rmtree

    def failing(path, *args, **kwargs):
        if kwargs.get("ignore_errors"):
            return real(path, *args, **kwargs)
        raise OSError("disk error")

    monkeypatch.setattr(il.shutil, "rmtree", failing)
    with pytest.raises(OSError, match="rollback incomplete; recovery files retained at"):
        with il.installed_sources(_source(tmp_path), destination):
            raise RuntimeError("setup failed")
    backups = _backups(tmp_path)
    assert len(backups) == 1
    _f = (backups[0] / "src" / "old.py")
    _got = _f.read_text()
    assert _got == "old\n"


# ---- remembered install directory --------------------------------------------

def _remember(tmp_path, destination):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "cfg")}
    il.remember_directory("linux", destination, home=tmp_path, env=env)
    return il.config_path("linux", home=tmp_path, env=env)


@posix_only
def test_the_remembered_pointer_is_owner_only_and_resolved(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    old = os.umask(0o022)
    try:
        pointer = _remember(tmp_path, link)
    finally:
        os.umask(old)
    assert pointer.stat().st_mode & 0o777 == 0o600
    assert pointer.read_text() == str(real.resolve()) + "\n"


def test_the_remembered_pointer_is_synced_to_disk_before_it_is_published(tmp_path, monkeypatch):
    calls = []
    real = os.fsync
    monkeypatch.setattr(il.os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    _remember(tmp_path, tmp_path / "install")
    assert len(calls) == 1


def test_a_failed_publish_leaves_no_temporary_pointer_behind(tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "cfg")}
    pointer = il.config_path("linux", home=tmp_path, env=env)
    pointer.mkdir(parents=True)  # a directory in the way makes the final replace fail
    with pytest.raises(OSError):
        il.remember_directory("linux", tmp_path / "install", home=tmp_path, env=env)
    assert sorted(p.name for p in pointer.parent.iterdir()) == [pointer.name]
