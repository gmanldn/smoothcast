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


def test_parent_pins_survive_idle_and_reap_after_both_release(retirement, monkeypatch):
    _, cache, old, new = retirement
    first, second = {}, {}
    try:
        monkeypatch.setattr(gp, "_parent_pins", first)
        assert gp.pin_snapshot(old / "server.py", cache)
        assert gp.pin_snapshot(old / "server.py", cache)
        assert len(first) == 1
        monkeypatch.setattr(gp, "_parent_pins", second)
        assert gp.pin_snapshot(old / "server.py", cache)
        assert len(second) == 1
        assert gp.prune_generations(cache) == []
        assert old.is_dir()
        gp.ipc_platform.release_lock(first.popitem()[1])
        assert gp.prune_generations(cache) == []
        assert old.is_dir()
        gp.ipc_platform.release_lock(second.popitem()[1])
        assert gp.prune_generations(cache) == [old.name]
        assert not old.exists() and new.is_dir()
        assert sorted(p.name for p in (cache / gp.RETENTION_DIR).iterdir()) == ["gate.lock"]
    finally:
        for fd in (*first.values(), *second.values()):
            gp.ipc_platform.release_lock(fd)


def test_retirement_refuses_contended_guard(retirement):
    _, cache, old, new = retirement
    with gp._retention_guard(cache):
        assert gp.prune_generations(cache) == []
    assert old.is_dir() and new.is_dir()


def test_pin_evidence_failure_preserves_all_candidates(retirement):
    _, cache, old, new = retirement
    with gp._retention_guard(cache) as root:
        (root / "unexpected-record").write_text("unknown", encoding="utf-8")
    assert gp.prune_generations(cache) == []
    assert old.is_dir() and new.is_dir()


def test_pin_refuses_already_retired_generation(retirement, monkeypatch):
    _, cache, old, _ = retirement
    assert gp.prune_generations(cache) == [old.name]
    pins = {}
    monkeypatch.setattr(gp, "_parent_pins", pins)
    assert not gp.pin_snapshot(old / "server.py", cache)
    assert not pins


def test_parent_pin_observation_precedes_child_scan(retirement, monkeypatch):
    _, cache, old, _ = retirement
    order = []
    monkeypatch.setattr(gp, "_pinned_generations", lambda root: order.append("pins") or set())
    monkeypatch.setattr(gp, "referenced_generations", lambda: order.append("children") or {old.name})
    assert gp.prune_generations(cache) == []
    assert order == ["pins", "children"] and old.is_dir()

def test_parent_process_exit_releases_kernel_pin(retirement):
    import subprocess
    import time

    _, cache, old, new = retirement
    src = Path(gp.__file__).parent
    ready = cache.parent / "pin-ready"
    # Explicit bounded handshake; the child holds the pin until stdin closes.
    code = ("import sys; from pathlib import Path; import generation_prune as gp; "
            "assert gp.pin_snapshot(Path(sys.argv[1]), Path(sys.argv[2])); "
            "Path(sys.argv[3]).touch(); sys.stdin.readline()")
    env = dict(os.environ, PYTHONPATH=str(src))
    proc = subprocess.Popen([sys.executable, "-c", code, str(old / "server.py"), str(cache),
                             str(ready)], env=env, stdin=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.is_file()
        assert gp.prune_generations(cache) == []
        assert old.is_dir()
    finally:
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    assert proc.returncode == 0
    assert gp.prune_generations(cache) == [old.name]
    assert new.is_dir()
