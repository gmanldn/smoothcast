"""Bounded asynchronous local-rendition admission and serving leases."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import threading
import time

import pytest

import portal_local_rendition as worker
from portal_local_rendition_cache import RenditionCache

LIMIT = 2 * 1024**2


def source(root, name, content):
    path = root / name
    path.write_bytes(content)
    return path, worker._generation(path), hashlib.sha256(content).hexdigest(), "video"


def wait_for(cache, args, expected):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if cache.request(*args) == expected:
            return
        time.sleep(.01)
    pytest.fail(f"rendition did not reach {expected}")


def output(root, payload=b"complete"):
    job = root / "local-rendition-fixture"
    job.mkdir()
    path = job / "media.mp4"
    path.write_bytes(payload)
    return path


def test_concurrent_requests_coalesce_by_verified_content(tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []
    first = source(tmp_path, "one.avi", b"same bytes")
    second = source(tmp_path, "two.avi", b"same bytes")
    other = source(tmp_path, "three.avi", b"different bytes")

    def prepare(path, root, kind, generation, **kwargs):
        calls.append(path)
        started.set()
        assert release.wait(5)
        return output(root)

    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT, prepare=prepare)
    try:
        assert cache.request(*first) == "pending"
        assert started.wait(5)
        with ThreadPoolExecutor(max_workers=8) as pool:
            assert set(pool.map(lambda _: cache.request(*second), range(32))) == {"pending"}
        assert cache.request(*other) == "busy"
        release.set()
        wait_for(cache, second, "ready")
        assert calls == [first[0]]
        with cache.lease(*second) as hit:
            assert hit and hit[0].read_bytes() == b"complete"
            assert worker._generation(hit[0]) == hit[1]
    finally:
        release.set()
        cache.close()


def test_active_range_lease_fences_eviction_and_shutdown(tmp_path):
    first = source(tmp_path, "one.avi", b"one")
    second = source(tmp_path, "two.avi", b"two")
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda path, root, *a, **kw: output(root, path.read_bytes()))
    try:
        assert cache.request(*first) == "pending"
        wait_for(cache, first, "ready")
        with cache.lease(*first) as hit:
            assert hit
            original = hit[0]
            assert cache.request(*second) == "busy"
            assert original.exists()
        assert cache.request(*second) == "pending"
        wait_for(cache, second, "ready")
        with cache.lease(*first) as missed:
            assert missed is None
        with cache.lease(*second) as hit:
            assert hit and hit[0].read_bytes() == b"two"
            cache.close()
            assert hit[0].exists()
            assert cache.request(*second) == "closed"
        assert not hit[0].exists()
        assert not list((tmp_path / "cache").iterdir())
    finally:
        cache.close()


def test_source_mutation_invalidates_ready_lookup_and_lease(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda path, root, *a, **kw: output(root))
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "ready")
        args[0].write_bytes(b"changed bytes")
        assert cache.request(*args) == "stale"
        with cache.lease(*args) as hit:
            assert hit is None
    finally:
        cache.close()


def test_failed_work_requires_explicit_retry(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    calls = []

    def prepare(path, root, *a, **kw):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("fixture encoder failure")
        return output(root)

    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT, prepare=prepare)
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "failed")
        assert cache.request(*args) == "failed"
        assert len(calls) == 1
        assert cache.request(*args, retry=True) == "pending"
        wait_for(cache, args, "ready")
        assert len(calls) == 2
    finally:
        cache.close()


def test_close_cancels_inflight_conversion_without_publication(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    started, cancelled = threading.Event(), threading.Event()

    def prepare(path, root, *a, **kw):
        started.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if kw["cancelled"]():
                cancelled.set()
                return output(root)
            time.sleep(.01)
        pytest.fail("worker did not receive cancellation")

    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT, prepare=prepare)
    try:
        assert cache.request(*args) == "pending"
        assert started.wait(5)
        cache.close()
        assert cancelled.wait(5)
        deadline = time.monotonic() + 5
        while list((tmp_path / "cache").iterdir()) and time.monotonic() < deadline:
            time.sleep(.01)
        assert not list((tmp_path / "cache").iterdir())
        with cache.lease(*args) as hit:
            assert hit is None
    finally:
        cache.close()


def test_runtime_shutdown_cancels_and_fences_prepared_output(tmp_path, monkeypatch):
    import task_runtime

    args = source(tmp_path, "one.avi", b"source")
    started = threading.Event()
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)

    def prepare(path, root, *a, **kw):
        started.set()
        deadline = time.monotonic() + 5
        while not kw["cancelled"]() and time.monotonic() < deadline:
            time.sleep(.01)
        assert kw["cancelled"]()
        return output(root)

    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT, prepare=prepare)
    try:
        assert cache.request(*args) == "pending"
        assert started.wait(5)
        assert runtime.shutdown(budget=5)
        with cache.lease(*args) as hit:
            assert hit is None
        assert cache.request(*args) == "failed"
        assert cache.request(*args, retry=True) == "busy"
        assert not list(cache._root.iterdir())
    finally:
        cache.close()
        runtime.shutdown()
