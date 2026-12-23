"""Bounded asynchronous local-rendition admission and serving leases."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import tempfile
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
        # A verified output is retained for the next run instead of being
        # discarded at shutdown (#5064); an active lease is still never evicted.
        assert hit[0].exists()
        restarted = RenditionCache(
            tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
            prepare=lambda *a, **kw: pytest.fail("re-encoded an adopted output"))
        try:
            assert restarted.request(*second) == "ready"
            with restarted.lease(*second) as reused:
                assert reused and reused[0].read_bytes() == b"two"
                assert reused[1] == hit[1]
        finally:
            restarted.close()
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
    started, partial_output_ready = threading.Event(), threading.Event()

    def prepare(path, root, *a, **kw):
        started.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if kw["cancelled"]():
                partial = output(root)
                # close() is asynchronous; signal after the partial output
                # exists so the cleanup assertion cannot race a late write.
                partial_output_ready.set()
                return partial
            time.sleep(.01)
        pytest.fail("worker did not receive cancellation")

    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT, prepare=prepare)
    try:
        assert cache.request(*args) == "pending"
        assert started.wait(5)
        cache.close()
        assert partial_output_ready.wait(5)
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


def _unique_output(root, payload):
    """A uniquely named worker job directory, as real preparation creates."""
    job = Path(tempfile.mkdtemp(prefix="local-rendition-", dir=root))
    path = job / "media.mp4"
    path.write_bytes(payload)
    return path


def test_verified_output_is_reused_across_restart(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda path, root, *a, **kw: output(root, path.read_bytes()))
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "ready")
        with cache.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"original"
            published, generation = hit
    finally:
        cache.close()
    assert published.exists()
    restarted = RenditionCache(
        tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
        prepare=lambda *a, **kw: pytest.fail("re-encoded an adopted output"))
    try:
        assert restarted.request(*args) == "ready"
        with restarted.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"original"
            assert hit[1] == generation
    finally:
        restarted.close()


def test_corrupt_manifest_is_discarded_and_rebuilt(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda path, root, *a, **kw: output(root, path.read_bytes()))
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "ready")
    finally:
        cache.close()
    manifest = tmp_path / "cache" / "renditions.json"
    assert manifest.is_file()
    manifest.write_bytes(b"{not json")
    restarted = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                               prepare=lambda path, root, *a, **kw: output(root, b"rebuilt"))
    try:
        assert restarted.request(*args) == "pending"   # untrusted receipt: re-encode
        wait_for(restarted, args, "ready")
        with restarted.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"rebuilt"
    finally:
        restarted.close()


def test_truncated_adopted_output_is_revalidated_before_use(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda path, root, *a, **kw: output(root, path.read_bytes()))
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "ready")
    finally:
        cache.close()
    (tmp_path / "cache" / "local-rendition-fixture" / "media.mp4").write_bytes(b"")
    calls = []

    def prepare(path, root, *a, **kw):
        calls.append(path)
        return output(root, b"rebuilt")

    restarted = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT, prepare=prepare)
    try:
        assert restarted.request(*args) == "pending"   # damaged output is never served
        wait_for(restarted, args, "ready")
        assert calls == [args[0]]
        with restarted.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"rebuilt"
    finally:
        restarted.close()


def test_unreferenced_crash_directory_is_reclaimed_on_start(tmp_path):
    leftover = tmp_path / "cache" / "local-rendition-crashed"
    leftover.mkdir(parents=True)
    (leftover / "media.mp4").write_bytes(b"partial")
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda *a, **kw: pytest.fail("unexpected preparation"))
    try:
        assert not leftover.exists()
    finally:
        cache.close()


def test_restart_keeps_the_bounded_lru_window(tmp_path):
    first = source(tmp_path, "one.avi", b"one")
    second = source(tmp_path, "two.avi", b"two")
    budget = 3 * LIMIT
    outputs = {}

    def prepare(path, root, *a, **kw):
        outputs[path] = _unique_output(root, path.read_bytes())
        return outputs[path]

    cache = RenditionCache(tmp_path / "cache", budget=budget, job_bytes=LIMIT,
                           max_entries=2, prepare=prepare)
    # Record the state at each publication lock release, not an arbitrary
    # scheduling window between two separately locked worker transitions.
    original_lock = cache._lock
    publications = []
    seen = set()

    class PublicationLock:
        def __enter__(self):
            original_lock.acquire()
            return self

        def __exit__(self, *exc):
            try:
                for key in cache._entries:
                    if key not in seen:
                        seen.add(key)
                        publications.append(cache._pending)
            finally:
                original_lock.release()

    cache._lock = PublicationLock()
    try:
        for args in (first, second):
            assert cache.request(*args) == "pending"
            wait_for(cache, args, "ready")
        assert publications == [None, None]
    finally:
        cache.close()
    oldest, newest = outputs[first[0]], outputs[second[0]]
    assert oldest.exists() and newest.exists()
    trimmed = RenditionCache(
        tmp_path / "cache", budget=budget, job_bytes=LIMIT, max_entries=1,
        prepare=lambda *a, **kw: pytest.fail("unexpected preparation"))
    try:
        assert not oldest.exists()          # least-recently-used output is dropped
        assert newest.exists()
        assert trimmed.request(*second) == "ready"
    finally:
        trimmed.close()


def test_manifest_write_failure_never_blocks_serving(tmp_path, monkeypatch):
    import cache_privacy

    args = source(tmp_path, "one.avi", b"original")
    monkeypatch.setattr(cache_privacy, "write_private_json_atomic",
                        lambda *a, **kw: (_ for _ in ()).throw(OSError("read-only cache")))
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda path, root, *a, **kw: output(root, path.read_bytes()))
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "ready")
        with cache.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"original"
    finally:
        cache.close()


def _adoption_args(tmp_path, payload=b"received"):
    args = source(tmp_path, "adopt.avi", b"original")
    received = _unique_output(tmp_path, payload)
    return args, received, (len(payload), hashlib.sha256(payload).hexdigest())


def test_adoption_publishes_through_the_shared_move_and_keeps_bytes(tmp_path):
    args, received, (size, digest) = _adoption_args(tmp_path)
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda *a, **kw: pytest.fail("unexpected preparation"))
    try:
        assert cache.adopt_verified(args[0], args[1], args[2], args[3], received, size, digest)
        assert not received.exists()
        with cache.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"received"
    finally:
        cache.close()


def test_crash_between_verification_and_rename_publishes_nothing(tmp_path, monkeypatch):
    """A crash at the rename leaves the received file untouched and no cache hit,
    including after a restart (#701: the move goes through store, not os.replace)."""
    import store
    args, received, (size, digest) = _adoption_args(tmp_path)

    def crash(src, dst):
        raise KeyboardInterrupt("simulated crash at the rename")

    monkeypatch.setattr(store, "move_file", crash)
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda *a, **kw: pytest.fail("unexpected preparation"))
    try:
        with pytest.raises(KeyboardInterrupt):
            cache.adopt_verified(args[0], args[1], args[2], args[3], received, size, digest)
        assert received.read_bytes() == b"received"
        with cache.lease(*args) as hit:
            assert not hit
    finally:
        cache.close()
    monkeypatch.undo()
    restarted = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                               prepare=lambda *a, **kw: None)
    try:
        with restarted.lease(*args) as hit:
            assert not hit
        assert not list((tmp_path / "cache").glob("local-rendition-*"))
    finally:
        restarted.close()


def test_move_file_keeps_the_source_when_the_rename_fails(tmp_path, monkeypatch):
    import store
    src = tmp_path / "a" / "media.mp4"
    src.parent.mkdir()
    src.write_bytes(b"x")
    dst_dir = tmp_path / "b"
    dst_dir.mkdir()

    def boom(a, b):
        raise OSError("cross-device")

    monkeypatch.setattr(store, "_replace", boom)
    with pytest.raises(OSError):
        store.move_file(src, dst_dir / "media.mp4")
    assert src.read_bytes() == b"x" and not (dst_dir / "media.mp4").exists()
    monkeypatch.undo()
    assert store.move_file(src, dst_dir / "media.mp4").read_bytes() == b"x"
    assert not src.exists()


def test_unpublished_output_removal_outlasts_a_slow_sharing_violation(tmp_path, monkeypatch):
    import portal_local_rendition_cache as module
    directory = tmp_path / "job"
    directory.mkdir()
    (directory / "media.mp4").write_bytes(b"x")
    real, attempts = module.shutil.rmtree, []

    def busy_four_times(path, *a, **kw):
        attempts.append(path)
        if len(attempts) <= 4:
            raise PermissionError(32, "sharing violation")
        real(path, *a, **kw)

    monkeypatch.setattr(module.shutil, "rmtree", busy_four_times)
    monkeypatch.setattr(module.time, "sleep", lambda s: None)
    module._discard_unpublished(directory)
    assert not directory.exists() and len(attempts) == 5


@pytest.mark.parametrize("aliases", [2, 3])
def test_restore_rejects_all_keys_aliasing_one_output(tmp_path, aliases):
    import json

    root = tmp_path / "cache"
    root.mkdir()
    shared = _unique_output(root, b"shared")
    distinct = _unique_output(root, b"distinct")
    sources = [source(tmp_path, f"source-{i}.avi", str(i).encode())
               for i in range(aliases + 1)]

    def record(path):
        return {"dir": path.parent.name, "generation": worker._generation(path),
                "size": path.stat().st_size}

    keys = [worker.rendition_key(args[2], args[3]) for args in sources]
    entries = {key: record(shared) for key in keys[:-1]}
    entries[keys[-1]] = record(distinct)
    manifest = root / "renditions.json"
    manifest.write_text(json.dumps({"version": 1, "entries": entries}), encoding="utf-8")
    cache = RenditionCache(root, budget=3 * LIMIT, job_bytes=LIMIT, max_entries=4,
                           prepare=lambda *a, **kw: pytest.fail("unexpected preparation"))
    try:
        for args in sources[:-1]:
            with cache.lease(*args) as hit:
                assert hit is None
        assert not shared.parent.exists()
        with cache.lease(*sources[-1]) as hit:
            assert hit and hit[0].read_bytes() == b"distinct"
        assert set(json.loads(manifest.read_text(encoding="utf-8"))["entries"]) == {keys[-1]}
    finally:
        cache.close()
