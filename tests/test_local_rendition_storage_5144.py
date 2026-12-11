"""Local prepared media reports exhausted storage truthfully (#5144).

Synthetic, deterministic and offline: no real disk pressure, encoder or
receiver. Failures are injected at the capacity check, the encoder write and
the post-encode boundary, and at the cache/route/UI boundaries that report them.
"""
import hashlib
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import guest_messages
import portal_local_preview as preview
import portal_local_preview_http as preview_http
import portal_local_rendition as worker
import portal_media
from portal_local_rendition_admission import RenditionAdmission
from portal_local_rendition_cache import RenditionCache

LIMIT = 2 * 1024**2
NO_SPACE = guest_messages.NO_SPACE


def source(root, name="source.avi", data=b"source"):
    """Verified-source identity, with the full digest the cache requires."""
    path = root / name
    path.write_bytes(data)
    return path, worker._generation(path), hashlib.sha256(data).hexdigest(), "video"


def wait_for(service, args, expected):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if service.request(*args) == expected:
            return
        time.sleep(.01)
    pytest.fail(f"admission did not reach {expected}")


def process(returncode=0):
    code = returncode

    class Process:
        stdout = None
        returncode = code
        def poll(self):
            return code
        def kill(self):
            return None
        def wait(self, timeout=None):
            return code
    return Process()


def test_prepare_refuses_low_space_without_creating_a_partial(tmp_path, monkeypatch):
    src, generation, _digest, kind = source(tmp_path)
    root = tmp_path / "jobs"
    root.mkdir()
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "fake-ffmpeg")
    monkeypatch.setattr(worker.shutil, "disk_usage",
                        lambda _: SimpleNamespace(free=worker.MIN_FREE))
    with pytest.raises(portal_media.MediaError) as exc:
        worker.prepare(src, root, kind, generation, max_bytes=LIMIT,
                       popen=lambda *a, **kw: pytest.fail("low space spawned an encoder"))
    assert (exc.value.status, exc.value.message) == (worker.STORAGE_STATUS, NO_SPACE)
    assert not list(root.iterdir())


def test_prepare_maps_encoder_exhaustion_and_reclaims_the_partial(tmp_path, monkeypatch):
    src, generation, _digest, kind = source(tmp_path)
    root = tmp_path / "jobs"
    root.mkdir()
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "fake-ffmpeg")
    # Room before the encoder starts, none left once it has run (#5144).
    free = iter([worker.MAX_BYTES * 2, worker.MIN_FREE - 1])
    monkeypatch.setattr(worker.shutil, "disk_usage",
                        lambda _: SimpleNamespace(free=next(free)))

    def popen(args, **kwargs):
        Path(args[-1]).write_bytes(b"partial output")
        return process(returncode=1)

    with pytest.raises(portal_media.MediaError) as exc:
        worker.prepare(src, root, kind, generation, max_bytes=LIMIT, popen=popen)
    assert (exc.value.status, exc.value.message) == (worker.STORAGE_STATUS, NO_SPACE)
    assert not list(root.iterdir())          # the private job directory is reclaimed
    assert src.read_bytes() == b"source"     # the original media is never touched


def test_prepare_classifies_write_errors_without_blaming_the_media(tmp_path, monkeypatch):
    src, generation, _digest, kind = source(tmp_path)
    root = tmp_path / "jobs"
    root.mkdir()
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "fake-ffmpeg")
    monkeypatch.setattr(worker.shutil, "disk_usage",
                        lambda _: SimpleNamespace(free=worker.MAX_BYTES * 2))

    def enospc(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    with pytest.raises(portal_media.MediaError) as exc:
        worker.prepare(src, root, kind, generation, max_bytes=LIMIT, popen=enospc)
    assert exc.value.status == worker.STORAGE_STATUS
    assert not list(root.iterdir())

    with pytest.raises(portal_media.MediaError) as exc:
        worker.prepare(src, root, kind, generation, max_bytes=LIMIT,
                       popen=lambda *a, **kw: process())   # an encoder that writes nothing
    assert exc.value.status == 422             # broken media is not a disk problem
    assert worker.storage_exhaustion(exc.value) is False
    assert worker.storage_exhaustion(OSError(28, "No space left on device")) is True
    assert worker.storage_exhaustion(OSError(5, "Input/output error")) is False


def test_storage_failure_is_reported_and_retried_only_when_capacity_returns(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    calls = []
    capacity = {"free": worker.MIN_FREE - 1}

    def prepare(path, root, kind, generation, **kwargs):
        calls.append(path)
        if len(calls) == 1:
            raise portal_media.MediaError(worker.STORAGE_STATUS, NO_SPACE)
        target = Path(tempfile.mkdtemp(dir=root)) / "media.mp4"
        target.write_bytes(b"prepared-compatible")
        return target

    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT, prepare=prepare,
                           disk_usage=lambda _: SimpleNamespace(free=capacity["free"]))
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "storage")
        for free in (0, LIMIT + worker.MIN_FREE - 1):
            capacity["free"] = free
            for _ in range(3):
                assert cache.request(*args) == "storage"
                assert cache.request(*args, retry=True) == "storage"

        def unavailable(_path):
            raise OSError("capacity unavailable")

        original_disk_usage = cache._disk_usage
        cache._disk_usage = unavailable
        assert cache.request(*args) == "storage"
        assert cache.request(*args, retry=True) == "storage"
        cache._disk_usage = original_disk_usage
        assert len(calls) == 1                  # still full: no repeated encoder work
        with cache.lease(*args) as hit:
            assert hit is None                  # never reported as a completed rendition
        assert not list(cache._root.iterdir())  # no partial survives the failure

        capacity["free"] = worker.MAX_BYTES * 2
        assert cache.request(*args, retry=True) == "pending"
        wait_for(cache, args, "ready")
        assert len(calls) == 2
        with cache.lease(*args) as hit:
            assert hit and hit[0].read_bytes() == b"prepared-compatible"
    finally:
        cache.close()


def test_media_failure_is_never_reported_as_storage(tmp_path):
    args = source(tmp_path, "one.avi", b"original")
    cache = RenditionCache(tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
                           prepare=lambda *a, **kw: (_ for _ in ()).throw(
                               OSError("fixture encoder failure")),
                           disk_usage=lambda _: SimpleNamespace(free=worker.MAX_BYTES * 2))
    try:
        assert cache.request(*args) == "pending"
        wait_for(cache, args, "failed")
        assert cache.request(*args) == "failed"
        assert cache.request(*args, retry=True) == "pending"
    finally:
        cache.close()


def test_admission_surfaces_storage_state_to_the_route(tmp_path):
    path, generation, _digest, kind = source(tmp_path, "one.avi", b"original")
    identity = (path, generation, kind)

    def prepare(*_a, **_kw):
        raise portal_media.MediaError(worker.STORAGE_STATUS, NO_SPACE)

    admission = RenditionAdmission(tmp_path / "cache", cache_factory=lambda root: RenditionCache(
        root, budget=LIMIT, job_bytes=LIMIT, prepare=prepare,
        disk_usage=lambda _: SimpleNamespace(free=worker.MIN_FREE - 1)))
    try:
        assert admission.request(*identity) == "verifying"
        wait_for(admission, identity, "storage")
        assert admission.request(*identity) == "storage"
    finally:
        admission.close()


class _Handler:
    """The minimum surface the prepared-local route uses, with no sockets."""

    class _Server:
        def __init__(self, service):
            self.local_renditions = service

        @staticmethod
        def session_csrf(token):
            return "session"

    def __init__(self, service):
        self.server = self._Server(service)
        self.headers = {"X-CSRF-Token": "session"}
        self.sent = []

    def _cookie_token(self):
        return "token"

    def _send(self, status, payload, *_args, **_kwargs):
        self.sent.append((status, payload))


class _Service:
    """Reports one fixed admission state, like the real rendition service."""

    def __init__(self, state):
        self.state = state
        self.requests = 0

    def get(self, *, create=False):
        return self

    def request(self, path, generation, kind, *, retry=False, route=None, audio=None):
        self.requests += 1
        return self.state


@pytest.mark.parametrize("state,status,message", [
    ("storage", 507, NO_SPACE),
    ("failed", 422, "Could not prepare local media"),
    ("stale", 409, "Could not prepare local media"),
])
def test_prepared_route_reports_storage_as_actionable_status(tmp_path, state, status, message):
    path = tmp_path / "original.avi"
    path.write_bytes(b"original")
    service = _Service(state)
    handler = _Handler(service)
    with pytest.raises(portal_media.MediaError) as exc:
        preview_http.serve(handler, {"path": str(path)},
                           {"preview": ["1"], "prepare": ["1"]},
                           head=False, write_headers=lambda *_a, **_kw: None)
    assert (exc.value.status, exc.value.message) == (status, message)
    assert handler.sent == []                   # nothing was reported as ready
    assert service.requests == 1


HARNESS = r"""
const assert=require("node:assert/strict");
const fetch=async()=>({ok:false,status:507,json:async()=>({ok:false,error:"There is not enough space on the SmoothCast computer. Free some space and try again."})});
const setTimeout=(fn)=>{void fn;return 1};
const clearTimeout=()=>{};
"""

SCENARIO = r"""
(async()=>{
  const reply=await descriptor("http://localhost/api/media/sample?preview=1&prepare=1",
                               {signal:{}},null);
  assert.equal(reply.status,507);
  assert.equal(reply.data.error,"There is not enough space on the SmoothCast computer. Free some space and try again.");
  assert.equal(preparationFailure(507,reply.data),reply.data.error);
  assert.equal(preparationFailure(507,null),"Not enough space on the SmoothCast computer. Free some space and try again.");
  assert.equal(preparationFailure(409,null),"Local source changed. Retry.");
  assert.equal(preparationFailure(422,{error:"internal detail"}),"Could not prepare local media. Retry or choose another item.");
  assert.equal(preparationFailure(503,null),"Could not prepare local media. Retry or choose another item.");
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_local_preview_surfaces_the_storage_message_without_leaking_other_details():
    script = preview.SCRIPT
    descriptor = script[script.index("async function descriptor"):
                        script.index("function preparationFailure")]
    failure = script[script.index("function preparationFailure"):
                     script.index("function waitPoll")]
    result = subprocess.run(["node", "-"], input=HARNESS + descriptor + failure + SCENARIO,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr + result.stdout


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_local_preview_script_is_valid_javascript():
    result = subprocess.run(["node", "--check", "-"], input=preview.SCRIPT,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("blocked", ["room", "worker"])
def test_storage_failure_survives_deferred_admission(tmp_path, monkeypatch, blocked):
    import portal_local_rendition_cache as cache_module

    args = source(tmp_path, "one.avi", b"original")
    capacity = {"free": LIMIT + worker.MIN_FREE}
    cache = RenditionCache(
        tmp_path / "cache", budget=LIMIT, job_bytes=LIMIT,
        prepare=lambda *a, **kw: pytest.fail("unexpected preparation"),
        disk_usage=lambda _: SimpleNamespace(free=capacity["free"]))
    key = worker.rendition_key(args[2], args[3])
    try:
        with cache._lock:
            cache._failed[key] = "storage"
        if blocked == "room":
            monkeypatch.setattr(cache, "_room", lambda: False)
        else:
            runtime = SimpleNamespace(scope=lambda **kw: object(),
                                      spawn_daemon=lambda *a, **kw: None)
            monkeypatch.setattr(cache_module.task_runtime, "shared", lambda: runtime)
        assert cache.request(*args) == "busy"
        assert cache._pending is None
        assert cache._failed.get(key) == "storage"
        capacity["free"] = 0
        assert cache.request(*args, retry=True) == "storage"
        assert cache._failed.get(key) == "storage"
    finally:
        cache.close()
