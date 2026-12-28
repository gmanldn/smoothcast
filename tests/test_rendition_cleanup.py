"""Granite 1: a cancelled rendition is never published, even when cleanup fails."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace

import pytest

import portal_local_rendition_cache as module
import portal_local_rendition as worker


@pytest.mark.parametrize("persistent", [False, True])
def test_cancelled_output_cleanup_is_bounded_and_does_not_hold_cache_lock(tmp_path, monkeypatch, persistent):
    source = tmp_path / "source.avi"
    source.write_bytes(b"original")
    generation = worker._generation(source)
    digest = sha256(b"original").hexdigest()
    key = worker.rendition_key(digest, "video")
    root = tmp_path / "cache"
    job = root / "local-rendition-fixture"
    prepared, release_prepare = threading.Event(), threading.Event()
    retrying, release_retry = threading.Event(), threading.Event()
    attempts, diagnostics = [], []
    real_delete = shutil.rmtree

    def prepare(*args, **kwargs):
        job.mkdir()
        path = job / "media.mp4"
        path.write_bytes(b"unpublished")
        prepared.set()
        assert release_prepare.wait(5)
        return path

    def delete(path, *args, **kwargs):
        if Path(path) != job:
            return real_delete(path, *args, **kwargs)
        attempts.append(path)
        if len(attempts) == 2:
            retrying.set()
            assert release_retry.wait(5)
        if len(attempts) == 1 or persistent:
            if kwargs.get("ignore_errors"):
                return
            raise PermissionError("synthetic sharing violation")
        return real_delete(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", delete)
    monkeypatch.setattr(module.error_log, "log_throttled", lambda *a, **kw: diagnostics.append(kw.get("code")))
    cache = module.RenditionCache(root, budget=2 * 1024**2, job_bytes=2 * 1024**2, prepare=prepare)
    # Drive the worker boundary directly with an admitted job and a deterministic scope.
    cache._pending = key
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(cache._work, key, source, generation, "video", SimpleNamespace(cancelled=False))
        try:
            assert prepared.wait(60)
            cache.close()
            release_prepare.set()
            assert retrying.wait(60), "transient deletion failure was not retried"
            # No waiting for the filesystem retry while holding the cache mutex.
            observed = threading.Event()

            def observe():
                with cache.lease(source, generation, digest, "video") as hit:
                    result = cache.request(source, generation, digest, "video"), hit, cache._pending
                observed.set()
                return result

            observation = pool.submit(observe)
            assert observed.wait(30), "cache mutex blocked by cleanup"
            assert observation.result(timeout=30) == ("closed", None, key)
        finally:
            release_prepare.set()
            release_retry.set()
        future.result(timeout=60)
    # One attempt per delay in _discard_unpublished (6 sleeps) plus the final one (#6139).
    assert len(attempts) == (7 if persistent else 2)
    assert diagnostics == (["runtime.background_job_failed"] if persistent else [])
    assert job.exists() is persistent
    assert not (root / "renditions.json").exists()
    assert not cache._entries
    assert cache._pending is None
    with cache.lease(source, generation, digest, "video") as hit:
        assert hit is None
