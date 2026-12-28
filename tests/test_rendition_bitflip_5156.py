"""A prepared rendition whose bytes rot in place is detected, discarded and rebuilt (#5156).

The oracle is the SHA-256 of the bytes the encoder wrote, independent of the cache's own
remembered evidence. The flip keeps size and modification time, so the cheap generation
check cannot see it; only re-reading the content can.
"""
import hashlib
import os
import threading
from pathlib import Path

import pytest

import mesh_rendition_reuse as reuse
import portal_media
import portal_local_rendition as worker
from portal_local_rendition_cache import RenditionCache

LIMIT = 2 * 1024**2
GOOD = b"complete rendition bytes"


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def rot_leaves_no_stat_trace(monkeypatch):
    """Real bit rot changes no inode field. Writing through the filesystem always bumps ctime,
    which the cheap generation would catch, so model rot by dropping ctime from the identity."""
    def generation(info):
        return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"
    monkeypatch.setattr(portal_media, "file_generation", generation)


def fixture(root):
    src = root / "one.avi"
    src.write_bytes(b"source bytes")
    args = (src, worker._generation(src), sha(b"source bytes"), "video")
    calls = []

    def prepare(path, directory, kind, generation, **kwargs):
        calls.append(path)
        job = Path(directory) / f"job-{len(calls)}"
        job.mkdir()
        (job / "media.mp4").write_bytes(GOOD)
        return job / "media.mp4"

    return RenditionCache(root / "cache", budget=4 * LIMIT, job_bytes=LIMIT, prepare=prepare), args, calls


def ready(cache, args):
    import time
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if cache.request(*args) == "ready":
            return True
        time.sleep(.02)
    return False


def rot(cache, args):
    """Flip one bit of the stored output, keeping its size and modification time."""
    with cache._lock:
        path = next(iter(cache._entries.values())).path
    before = path.stat()
    data = bytearray(path.read_bytes())
    data[3] ^= 0x01
    with open(path, "r+b") as handle:
        handle.write(bytes(data))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size and sha(bytes(data)) != sha(GOOD)
    return path


def test_a_bit_flipped_rendition_is_never_offered_and_is_rebuilt_on_the_next_request(tmp_path):
    cache, args, calls = fixture(tmp_path)
    try:
        assert cache.request(*args) == "pending" and ready(cache, args)
        assert reuse.offer(cache, *args)["sha256"] == sha(GOOD)   # evidence is now remembered
        rot(cache, args)
        assert reuse.offer(cache, *args) is None                    # corrupt bytes are not offered as valid
        assert cache.request(*args) == "pending"                    # discarded; rebuilt, not served
        assert ready(cache, args) and len(calls) == 2
        assert reuse.offer(cache, *args)["sha256"] == sha(GOOD)
    finally:
        cache.close()


def test_a_leased_corrupt_rendition_stops_new_leases_but_finishes_the_active_read(tmp_path):
    cache, args, calls = fixture(tmp_path)
    try:
        assert cache.request(*args) == "pending" and ready(cache, args)
        assert reuse.offer(cache, *args) is not None
        with cache.lease(*args) as hit:
            assert hit is not None
            path = rot(cache, args)
            assert reuse.offer(cache, *args) is None
            with cache.lease(*args) as second:
                assert second is None                                # no new reader gets rotten bytes
            assert path.exists()                                      # the active reader is not cut off
            assert cache.request(*args) == "busy"                    # cannot discard under a lease yet
        assert cache.request(*args) == "pending" and ready(cache, args) and len(calls) == 2
    finally:
        cache.close()


def test_a_healthy_rendition_is_offered_again_without_rebuilding(tmp_path):
    cache, args, calls = fixture(tmp_path)
    try:
        assert cache.request(*args) == "pending" and ready(cache, args)
        first = reuse.offer(cache, *args)
        assert reuse.offer(cache, *args) == first and len(calls) == 1
    finally:
        cache.close()


def test_concurrent_offers_over_a_rotten_rendition_all_refuse(tmp_path):
    cache, args, calls = fixture(tmp_path)
    try:
        assert cache.request(*args) == "pending" and ready(cache, args)
        assert reuse.offer(cache, *args) is not None
        rot(cache, args)
        results = []
        threads = [threading.Thread(target=lambda: results.append(reuse.offer(cache, *args))) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert results == [None] * 4
    finally:
        cache.close()
