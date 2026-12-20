"""store.promote_file and replace_bytes(mode=) (#2819); hermetic, synthetic data."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import store  # noqa: E402

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")


def test_promote_replaces_target_and_consumes_source(tmp_path):
    src, dst = tmp_path / "a.part", tmp_path / "a"
    dst.write_bytes(b"old")
    src.write_bytes(b"new")
    assert store.promote_file(src, dst) == dst
    assert dst.read_bytes() == b"new" and not src.exists()


@posix
def test_promote_applies_mode(tmp_path):
    src, dst = tmp_path / "a.part", tmp_path / "a"
    src.write_bytes(b"x")
    store.promote_file(src, dst, mode=0o640)
    assert stat.S_IMODE(dst.stat().st_mode) == 0o640


def test_promote_rejects_cross_directory(tmp_path):
    (tmp_path / "d").mkdir()
    src = tmp_path / "a.part"
    src.write_bytes(b"x")
    with pytest.raises(ValueError):
        store.promote_file(src, tmp_path / "d" / "a")
    assert src.exists()


def test_promote_failure_removes_source_and_keeps_target(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.part", tmp_path / "a"
    dst.write_bytes(b"old")
    src.write_bytes(b"new")

    def boom(*_a):
        raise OSError(28, "disk full")
    monkeypatch.setattr(store, "_replace", boom)
    with pytest.raises(OSError):
        store.promote_file(src, dst)
    assert dst.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a"]


def test_promote_failure_keep_source_for_resume(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.part", tmp_path / "a"
    src.write_bytes(b"partial")
    monkeypatch.setattr(store, "_replace", lambda *_a: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        store.promote_file(src, dst, keep_source=True)
    assert src.read_bytes() == b"partial" and not dst.exists()


def test_promote_missing_source_raises(tmp_path):
    with pytest.raises(OSError):
        store.promote_file(tmp_path / "none.part", tmp_path / "none")


def test_promote_fsyncs_file_then_directory(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.part", tmp_path / "a"
    src.write_bytes(b"x")
    calls = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    store.promote_file(src, dst)
    assert len(calls) == (1 if os.name == "nt" else 2)
    calls.clear()
    src.write_bytes(b"y")
    store.promote_file(src, dst, durable=False)
    assert calls == []


@posix
def test_replace_bytes_mode_applied_and_failure_leaves_no_temp(tmp_path):
    target = tmp_path / "launcher"
    store.replace_bytes(target, b"#!/bin/sh\n", mode=0o700)
    assert stat.S_IMODE(target.stat().st_mode) == 0o700

    def boom():
        raise RuntimeError("crash")
    with pytest.raises(RuntimeError):
        store.replace_bytes(target, b"other", mode=0o755, before_replace=boom)
    assert target.read_bytes() == b"#!/bin/sh\n"
    assert [p.name for p in tmp_path.iterdir()] == ["launcher"]


def test_promote_keep_source_leaves_partial_on_failure(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.part", tmp_path / "a"
    src.write_bytes(b"x")
    monkeypatch.setattr(store, "_replace", lambda *_a, **_k: (_ for _ in ()).throw(OSError("no")))
    with pytest.raises(OSError):
        store.promote_file(src, dst, durable=False, keep_source=True)
    assert src.read_bytes() == b"x" and not dst.exists()


def test_create_exclusive_writes_owner_only_and_leaves_no_temp(tmp_path):
    target = tmp_path / "marker"
    store.create_exclusive(target, b"secret", mode=0o600)
    assert target.read_bytes() == b"secret"
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["marker"]


def test_create_exclusive_refuses_existing_and_keeps_original(tmp_path):
    target = tmp_path / "marker"
    target.write_bytes(b"first")
    with pytest.raises(FileExistsError):
        store.create_exclusive(target, b"second")
    assert target.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["marker"]


def test_create_exclusive_two_creators_race_has_one_winner(tmp_path):
    import threading
    target = tmp_path / "marker"
    barrier = threading.Barrier(8)
    results = []

    def create(i):
        barrier.wait()
        try:
            store.create_exclusive(target, f"creator-{i}".encode())
            results.append(i)
        except FileExistsError:
            results.append(None)

    threads = [threading.Thread(target=create, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [r for r in results if r is not None]
    assert len(winners) == 1 and len(results) == 8
    assert target.read_bytes() == f"creator-{winners[0]}".encode()
    assert [p.name for p in tmp_path.iterdir()] == ["marker"]
