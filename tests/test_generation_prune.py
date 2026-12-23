"""Cheap deterministic HLS retirement evidence checks; no real process inspection."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import generation_prune as gp


@pytest.fixture
def retirement(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    proc.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    old = cache / "hls-generation-000000000001"
    new = cache / "hls-generation-000000000002"
    for i, directory in enumerate((old, new)):
        directory.mkdir()
        (directory / "server.py").write_text("pass", encoding="utf-8")
        os.utime(directory, (100 + i, 100 + i))
    scan = gp.referenced_generations
    monkeypatch.setattr(gp, "referenced_generations", lambda: scan(proc))
    monkeypatch.setattr(gp, "KEEP_NEWEST", 1)
    return proc, cache, old, new


@pytest.mark.parametrize("error", [PermissionError(errno.EACCES, "denied"),
                                   OSError(errno.EIO, "unreadable"),
                                   FileNotFoundError(errno.ENOENT, "missing"),
                                   ProcessLookupError(errno.ESRCH, "unknown")])
def test_uncertain_live_pid_prevents_all_retirement(retirement, monkeypatch, error):
    proc, cache, old, new = retirement
    pid = proc / "123"
    pid.mkdir()
    read = Path.read_bytes

    def unreadable(path):
        if path == pid / "cmdline":
            raise error
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", unreadable)
    assert gp.referenced_generations() is None
    assert gp.prune_generations(cache) == []
    assert old.is_dir() and new.is_dir()


def test_vanished_pid_and_non_pid_entries_do_not_block_retirement(retirement, monkeypatch):
    proc, cache, old, new = retirement
    pid = proc / "123"
    pid.mkdir()
    (proc / "self").mkdir()
    read = Path.read_bytes

    def exited(path):
        if path == pid / "cmdline":
            pid.rmdir()
            raise FileNotFoundError(errno.ENOENT, "exited")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", exited)
    assert gp.prune_generations(cache) == [old.name]
    assert not old.exists() and new.is_dir()


def test_live_reference_protects_old_generation(retirement):
    proc, cache, old, new = retirement
    pid = proc / "123"
    pid.mkdir()
    (pid / "cmdline").write_bytes(f"python\0{old / 'server.py'}\0".encode())
    assert gp.referenced_generations() == {old.name}
    assert gp.prune_generations(cache) == []
    assert old.is_dir() and new.is_dir()


def test_failed_deletion_is_not_reported_as_retired(retirement, monkeypatch):
    _, cache, old, new = retirement

    def denied(_path):
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(gp.shutil, "rmtree", denied)
    assert gp.prune_generations(cache) == []
    assert old.is_dir() and new.is_dir()


def test_missing_process_root_is_unknown(tmp_path):
    assert gp.referenced_generations(tmp_path / "absent") is None
