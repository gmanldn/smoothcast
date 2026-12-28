"""Windows settings writes: no lock starvation, no lost replace (#9784), simulated on POSIX."""
from __future__ import annotations

import errno
import multiprocessing
import os
from pathlib import Path
import sys
import time
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import config_read
import store


def _fake_msvcrt():
    """``msvcrt.locking`` backed by real cross-process byte-range locks."""
    import fcntl

    def locking(fd, mode, count):
        flags = fcntl.LOCK_UN if mode == 0 else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.lockf(fd, flags, count, os.lseek(fd, 0, os.SEEK_CUR))
        except BlockingIOError as exc:
            raise PermissionError(errno.EACCES, "locked") from exc

    return types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)


def _save_back_to_back(path: str, started, stop, cycles) -> None:
    sys.modules["msvcrt"] = _fake_msvcrt()
    config_read._WINDOWS_LOCKS = True
    end = time.monotonic() + 30
    while not stop.is_set() and time.monotonic() < end:
        with config_read.advisory_lock(Path(path)):
            cycles.value += 1
            started.set()
            time.sleep(0.03)


@pytest.mark.skipif(os.name == "nt", reason="simulates the Windows lock with POSIX record locks")
def test_a_writer_that_relocks_at_once_cannot_starve_a_waiter(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "msvcrt", _fake_msvcrt())
    monkeypatch.setattr(config_read, "_WINDOWS_LOCKS", True)
    path = tmp_path / "config.json"
    context = multiprocessing.get_context("spawn")
    started, stop = context.Event(), context.Event()
    cycles = context.Value("i", 0)
    holder = context.Process(target=_save_back_to_back, args=(str(path), started, stop, cycles))
    holder.start()
    try:
        assert started.wait(20)
        waited = []
        for _ in range(5):
            before = cycles.value
            with config_read.advisory_lock(path, 5.0):
                waited.append(cycles.value - before)
        # One hold in progress, plus slack for a loaded machine; unfair polling takes dozens.
        assert max(waited) <= 4, waited
    finally:
        stop.set()
        holder.join(20)
    assert holder.exitcode == 0


def test_replace_finds_the_brief_gap_a_busy_reader_leaves(tmp_path, monkeypatch):
    """The target is free for 10 ms in every 100 ms, between the old backoff samples; the 5 s bound must be enough."""
    source, target = tmp_path / "new", tmp_path / "config.json"
    source.write_text("new")
    clock = [0.0]
    real_replace = os.replace

    def held_replace(src, dst):
        if not 0.070 <= clock[0] % 0.1 < 0.080 or clock[0] < 3.0:
            raise PermissionError(errno.EACCES, "held by a reader")
        real_replace(src, dst)

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(store, "os", types.SimpleNamespace(name="nt", replace=held_replace))
    monkeypatch.setattr(store, "time", types.SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    store._replace(source, target)
    assert target.read_text() == "new"
    assert clock[0] < 5.0


def test_replace_gives_up_after_the_bound(tmp_path, monkeypatch):
    clock = [0.0]

    def held_replace(src, dst):
        raise PermissionError(errno.EACCES, "held")

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(store, "os", types.SimpleNamespace(name="nt", replace=held_replace))
    monkeypatch.setattr(store, "time", types.SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    with pytest.raises(PermissionError):
        store._replace(tmp_path / "a", tmp_path / "b")
    assert 5.0 <= clock[0] < 5.1
