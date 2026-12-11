"""Source verification and rendition cache composed without browser trust."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import tempfile
import threading
import time

import pytest

import portal_local_rendition as worker
from portal_local_rendition_admission import RenditionAdmission
from portal_local_rendition_cache import RenditionCache

LIMIT = 2 * 1024**2


def fixture_source(root, name="source.avi", data=b"source"):
    path = root / name
    path.write_bytes(data)
    return path, worker._generation(path), "video"


def wait_for(service, args, expected):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if service.request(*args) == expected:
            return
        time.sleep(.01)
    pytest.fail(f"rendition admission did not reach {expected}")


def service_for(root, *, verify=worker.verified_digest, prepare=None, capacity=64):
    def default_prepare(path, directory, *args, **kwargs):
        from pathlib import Path
        job = Path(tempfile.mkdtemp(dir=directory))
        target = job / "media.mp4"
        target.write_bytes(path.read_bytes())
        return target

    return RenditionAdmission(root, max_identities=capacity, verify=verify,
                              cache_factory=lambda directory: RenditionCache(
                                  directory, budget=LIMIT, job_bytes=LIMIT,
                                  prepare=prepare or default_prepare))


def test_verification_coalesces_and_never_serves_unverified_media(tmp_path):
    started, release = threading.Event(), threading.Event()
    first = fixture_source(tmp_path)
    second = fixture_source(tmp_path, "other.avi", b"other")
    seen = []

    def verify(path, generation, **kwargs):
        seen.append(path)
        started.set()
        assert release.wait(5)
        return worker.verified_digest(path, generation, **kwargs)

    service = service_for(tmp_path / "cache", verify=verify)
    try:
        assert service.request(*first) == "verifying"
        assert started.wait(5)
        with ThreadPoolExecutor(max_workers=8) as pool:
            assert set(pool.map(lambda _: service.request(*first), range(32))) == {"verifying"}
        assert service.request(*second) == "busy"
        with service.lease(*first) as hit:
            assert hit is None
        release.set()
        wait_for(service, first, "ready")
        with service.lease(*first) as hit:
            assert hit and hit[0].read_bytes() == b"source"
        assert seen == [first[0]]
    finally:
        release.set()
        service.close()


def test_verified_identical_files_reuse_one_conversion(tmp_path):
    first = fixture_source(tmp_path)
    second = fixture_source(tmp_path, "duplicate.avi")
    converted = []

    def prepare(path, directory, *args, **kwargs):
        from pathlib import Path
        converted.append(path)
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(b"prepared")
        return target

    service = service_for(tmp_path / "cache", prepare=prepare)
    try:
        wait_for(service, first, "ready")
        wait_for(service, second, "ready")
        with service.lease(*first) as one, service.lease(*second) as two:
            assert one == two
        assert converted == [first[0]]
        second[0].write_bytes(b"new source")
        assert service.request(*second) == "stale"
        with service.lease(*second) as hit:
            assert hit is None
    finally:
        service.close()


@pytest.mark.parametrize("result", [None, "", "a"*63, "G"*64, "bad"])
def test_invalid_verification_never_admits_encoder(tmp_path, result):
    args = fixture_source(tmp_path)
    calls = []
    service = service_for(tmp_path / "cache", verify=lambda *a, **kw: result,
                          prepare=lambda *a, **kw: calls.append(a))
    try:
        wait_for(service, args, "failed")
        assert service.request(*args) == "failed"
        with service.lease(*args) as hit:
            assert hit is None
        assert not calls
    finally:
        service.close()


def test_failed_verification_requires_explicit_retry(tmp_path):
    args = fixture_source(tmp_path)
    calls = []

    def verify(path, generation, **kwargs):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("fixture failure")
        return hashlib.sha256(path.read_bytes()).hexdigest()

    service = service_for(tmp_path / "cache", verify=verify)
    try:
        wait_for(service, args, "failed")
        assert service.request(*args) == "failed"
        assert len(calls) == 1
        assert service.request(*args, retry=True) == "verifying"
        wait_for(service, args, "ready")
        assert len(calls) == 2
    finally:
        service.close()


def test_verification_receipts_are_bounded_and_rechecked(tmp_path):
    first = fixture_source(tmp_path)
    second = fixture_source(tmp_path, "other.avi", b"other")
    service = service_for(tmp_path / "cache", capacity=1)
    try:
        wait_for(service, first, "ready")
        wait_for(service, second, "ready")
        with service.lease(*first) as hit:
            assert hit is None
        assert service.request(*first) == "verifying"
    finally:
        service.close()


def test_shutdown_cancels_hash_and_discards_late_receipt(tmp_path):
    args = fixture_source(tmp_path)
    started, finished = threading.Event(), threading.Event()

    def verify(path, generation, *, cancelled):
        started.set()
        deadline = time.monotonic() + 5
        while not cancelled() and time.monotonic() < deadline:
            time.sleep(.01)
        assert cancelled()
        finished.set()
        return hashlib.sha256(path.read_bytes()).hexdigest()

    service = service_for(tmp_path / "cache", verify=verify)
    try:
        assert service.request(*args) == "verifying"
        assert started.wait(5)
        service.close()
        assert finished.wait(5)
        assert service.request(*args) == "closed"
        with service.lease(*args) as hit:
            assert hit is None
    finally:
        service.close()


def test_runtime_admission_refusal_does_not_strand_verification(tmp_path, monkeypatch):
    import task_runtime

    args = fixture_source(tmp_path)
    service = service_for(tmp_path / "cache")
    runtime = task_runtime.Runtime()
    assert runtime.shutdown()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(task_runtime, "shared", lambda: runtime)
            assert service.request(*args) == "busy"
            assert service.request(*args) == "busy"
            with service.lease(*args) as hit:
                assert hit is None
        assert service.request(*args) == "verifying"
        wait_for(service, args, "ready")
    finally:
        service.close()


def test_remux_profiles_share_source_verification_but_not_outputs(tmp_path):
    from pathlib import Path
    from portal_local_route import Route

    args = fixture_source(tmp_path)
    first = Route("remux", 0, 1)
    second = Route("remux", 0, 2)
    verified, converted = [], []

    def verify(path, generation, **kwargs):
        verified.append(path)
        return worker.verified_digest(path, generation, **kwargs)

    def prepare(path, directory, *args, route=None, **kwargs):
        converted.append(route)
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(str(route.audio_index if route else "transcode").encode())
        return target

    service = RenditionAdmission(tmp_path / "cache", verify=verify,
                                cache_factory=lambda directory: RenditionCache(
                                    directory, budget=3*LIMIT, job_bytes=LIMIT,
                                    prepare=prepare))

    def ready(route):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = service.request(*args, route=route)
            assert state not in {"failed", "stale", "closed"}
            if state == "ready":
                return
            time.sleep(.01)
        pytest.fail("profile not ready")

    try:
        ready(first)
        with service.lease(*args, route=second) as miss:
            assert miss is None
        with service.lease(*args) as miss:
            assert miss is None
        with service.lease(*args, route=first) as original:
            assert original and original[0].read_bytes() == b"1"
            ready(second)
            ready(None)
            with service.lease(*args, route=second) as other:
                assert other and other[0].read_bytes() == b"2"
                assert other[0] != original[0]
            with service.lease(*args) as encoded:
                assert encoded and encoded[0].read_bytes() == b"transcode"
                assert encoded[0] != original[0]
            ready(first)
            with service.lease(*args, route=first) as repeated:
                assert original == repeated
        assert verified == [args[0]]
        assert converted == [first, second, None]
        args[0].write_bytes(b"changed")
        for route in (first, second, None):
            assert service.request(*args, route=route) == "stale"
            with service.lease(*args, route=route) as miss:
                assert miss is None
    finally:
        service.close()


def test_failed_remux_does_not_poison_transcode_fallback(tmp_path):
    from pathlib import Path
    from portal_local_route import Route

    args = fixture_source(tmp_path)
    route = Route("remux", 0, 1)
    converted = []

    def prepare(path, directory, *args, route=None, **kwargs):
        converted.append(route)
        if route is not None:
            raise OSError("synthetic remux refusal")
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(b"encoded")
        return target

    service = service_for(tmp_path / "cache", prepare=prepare)
    try:
        deadline = time.monotonic() + 5
        while service.request(*args, route=route) != "failed":
            assert time.monotonic() < deadline
            time.sleep(.01)
        wait_for(service, args, "ready")
        assert service.request(*args, route=route) == "failed"
        with service.lease(*args, route=route) as miss:
            assert miss is None
        with service.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"encoded"
        assert converted == [route, None]
    finally:
        service.close()


@pytest.mark.parametrize("route_mode", ["direct", "transcode", "unavailable"])
def test_invalid_remux_plan_rejected_before_source_verification(tmp_path, route_mode):
    from portal_local_route import Route

    args = fixture_source(tmp_path)
    seen = []
    service = service_for(tmp_path / "cache", verify=lambda *a, **kw: seen.append(a))
    try:
        with pytest.raises(ValueError):
            service.request(*args, route=Route(route_mode))
        with pytest.raises(ValueError):
            with service.lease(*args, route=Route(route_mode)):
                pytest.fail("invalid profile admitted")
        assert not seen
    finally:
        service.close()
