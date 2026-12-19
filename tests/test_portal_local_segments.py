"""Segment store: atomic, bounded, verified, request-independent paths."""
import hashlib
import os

import pytest

from portal_local_segments import INIT, SegmentStore, sweep

GEN = "a"*64
OTHER = "b"*64


def sha(data):
    return hashlib.sha256(data).hexdigest()


def test_roundtrip_and_digest_verified(tmp_path):
    s = SegmentStore(tmp_path, GEN)
    assert s.put(0, b"abc") == (3, sha(b"abc"))
    assert s.put(INIT, b"ini") == (3, sha(b"ini"))
    assert s.read(0, 3, sha(b"abc")) == b"abc"
    assert s.read(INIT, 3, sha(b"ini")) == b"ini"
    assert s.read(0, 3, sha(b"xyz")) is None
    assert s.read(0, 4, sha(b"abc")) is None
    assert s.read(1, 3, sha(b"abc")) is None


def test_tamper_and_symlink_rejected(tmp_path):
    s = SegmentStore(tmp_path, GEN)
    s.put(0, b"abc")
    path = tmp_path / GEN / "0.m4s"
    path.write_bytes(b"abd")
    assert s.read(0, 3, sha(b"abc")) is None
    path.unlink()
    outside = tmp_path / "outside"
    outside.write_bytes(b"abc")
    os.symlink(outside, path)
    assert s.read(0, 3, sha(b"abc")) is None


def test_no_partial_file_visible_on_failed_write(tmp_path, monkeypatch):
    s = SegmentStore(tmp_path, GEN)
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError()))
    assert s.put(0, b"abc") is None
    assert sorted(os.listdir(tmp_path / GEN)) == []
    assert s.read(0, 3, sha(b"abc")) is None


def test_size_cap_counts_replacement_once(tmp_path):
    s = SegmentStore(tmp_path, GEN, byte_limit=10)
    assert s.put(0, b"123456")
    assert s.put(1, b"12345") is None
    assert s.put(0, b"1234567890")
    assert s.put(1, b"1") is None


@pytest.mark.parametrize("key", ["../x", "0", -1, 16384, True, None, "init.mp4", 1.0])
def test_keys_never_become_paths(tmp_path, key):
    s = SegmentStore(tmp_path, GEN)
    assert s.put(key, b"a") is None
    assert s.read(key, 1, sha(b"a")) is None
    assert os.listdir(tmp_path / GEN) == []


@pytest.mark.parametrize("data", [b"", "text", None])
def test_rejects_empty_or_non_bytes(tmp_path, data):
    assert SegmentStore(tmp_path, GEN).put(0, data) is None


@pytest.mark.parametrize("gen", ["../" + "a"*61, "A"*64, "a"*63, None])
def test_generation_must_be_digest(tmp_path, gen):
    with pytest.raises(ValueError):
        SegmentStore(tmp_path, gen)


def test_close_removes_files_and_blocks_use(tmp_path):
    s = SegmentStore(tmp_path, GEN)
    s.put(0, b"abc")
    s.close()
    assert not (tmp_path / GEN).exists()
    assert s.put(0, b"abc") is None
    assert s.read(0, 3, sha(b"abc")) is None
    assert not (tmp_path / GEN).exists()


def test_sweep_removes_only_stale_generation_dirs(tmp_path):
    SegmentStore(tmp_path, GEN).put(0, b"a")
    SegmentStore(tmp_path, OTHER).put(0, b"a")
    (tmp_path / "keepme").mkdir()
    assert sweep(tmp_path, GEN) == 1
    assert (tmp_path / GEN).is_dir() and not (tmp_path / OTHER).exists()
    assert (tmp_path / "keepme").is_dir()
    assert sweep(tmp_path / "missing") == 0
