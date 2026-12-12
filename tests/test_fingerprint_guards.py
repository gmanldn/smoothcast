"""Literal guards for the content key: chunking, thresholds, key shape and cache bounds."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import fingerprint as fp  # noqa: E402

MIB = 1024 * 1024


def expect(size, parts):
    h = hashlib.sha256(str(size).encode())
    for part in parts:
        h.update(part)
    return "qh:" + h.hexdigest()[:32]


def test_constants():
    assert fp.CHUNK == 4 * MIB and fp.PREFIX == "qh:"


def test_empty_and_small_files_hash_the_size_and_the_whole_content(tmp_path):
    empty = tmp_path / "e"
    empty.write_bytes(b"")
    assert fp.quick_hash(empty) == expect(0, [b""])
    small = tmp_path / "s"
    small.write_bytes(b"hello")
    assert fp.quick_hash(small) == expect(5, [b"hello"])
    assert fp.quick_hash(str(small)) == fp.quick_hash(small)


def test_a_file_of_exactly_three_chunks_is_still_hashed_whole(tmp_path):
    data = bytes(range(256)) * (3 * fp.CHUNK // 256)
    path = tmp_path / "w"
    path.write_bytes(data)
    assert len(data) == 3 * fp.CHUNK
    assert fp.quick_hash(path) == expect(len(data), [data])


def test_a_larger_file_hashes_first_middle_and_last_chunks_only(tmp_path):
    size = 3 * fp.CHUNK + 1000
    blob = bytearray(size)
    blob[0:fp.CHUNK] = b"A" * fp.CHUNK
    mid = (size - fp.CHUNK) // 2
    blob[mid:mid + fp.CHUNK] = b"B" * fp.CHUNK
    blob[size - fp.CHUNK:] = b"C" * fp.CHUNK
    path = tmp_path / "big"
    path.write_bytes(bytes(blob))
    want = expect(size, [bytes(blob[0:fp.CHUNK]), bytes(blob[mid:mid + fp.CHUNK]), bytes(blob[size - fp.CHUNK:])])
    assert fp.quick_hash(path) == want
    # bytes between the sampled windows do not change the key; sampled bytes and size do
    unsampled = fp.CHUNK + 5
    assert unsampled < mid
    blob[unsampled] ^= 0xFF
    path.write_bytes(bytes(blob))
    assert fp.quick_hash(path) == want
    blob[0] ^= 0xFF
    path.write_bytes(bytes(blob))
    assert fp.quick_hash(path) != want


def test_a_missing_file_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        fp.quick_hash(tmp_path / "nope")


@pytest.mark.parametrize("key", ["qh:" + "0" * 32, "qh:" + "abcdef0123456789" * 2])
def test_valid_keys_pass_through_unchanged(key):
    assert fp.valid_key(key) == key


@pytest.mark.parametrize("key", [
    "qh:" + "0" * 31, "qh:" + "0" * 33, "qh:" + "A" * 32, "qh:" + "g" * 32, "QH:" + "0" * 32,
    " qh:" + "0" * 32, "qh:" + "0" * 32 + "\n", "", None, 5, b"qh:" + b"0" * 32])
def test_malformed_keys_are_rejected(key):
    assert fp.valid_key(key) is None


def test_quick_hash_output_is_a_valid_key(tmp_path):
    path = tmp_path / "k"
    path.write_bytes(b"x")
    assert fp.valid_key(fp.quick_hash(path)) is not None


def test_cache_default_limit_and_oldest_first_eviction(tmp_path):
    cache = fp.KeyCache(hasher=lambda name: "qh:" + "1" * 32, limit=2)
    files = []
    for name in "abc":
        p = tmp_path / name
        p.write_bytes(b"1")
        files.append(str(p))
    ident = cache._identity
    for name in files:
        cache._compute(name, ident(name))
    assert list(cache._cache) == files[1:]
    assert fp.KeyCache()._limit == 512
    cache._compute(files[1], ident(files[1]))        # refreshing moves it to the newest slot
    cache._compute(files[2], ident(files[2]))
    cache._compute(files[0], ident(files[0]))
    assert list(cache._cache) == [files[2], files[0]]
    cache.close()


def test_a_file_changed_while_hashing_is_not_cached(tmp_path):
    p = tmp_path / "f"
    p.write_bytes(b"1")
    cache = fp.KeyCache(hasher=lambda name: "qh:" + "2" * 32)
    ident = cache._identity(str(p))
    p.write_bytes(b"22")
    cache._compute(str(p), ident)
    assert str(p) not in cache._cache
    cache.close()
