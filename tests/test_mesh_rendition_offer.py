"""A node offers its verified rendition identity on the mesh entry route (#5065).

Oracle, independent of the production offer code: a peer learns the identity of
a rendition only when this node already prepared and verified it for the exact
shared file, the request thread that answers never hashes, verifies or converts,
and a second node that fetches those bytes plays without converting again.
Fake nodes only: no sockets, receivers or encoders.
"""
import hashlib
from pathlib import Path
import shutil
import tempfile
import threading
import time

import pytest

import library_replication as lr
import mesh_rendition_reuse as reuse
import portal_local_preview_http as preview_http
import portal_local_rendition as worker
import portal_local_rendition_cache
from portal_local_rendition_admission import RenditionAdmission
from portal_local_rendition_cache import RenditionCache
from test_library_replication import origin

LIMIT = 2 * 1024**2
RENDITION = b"prepared and verified rendition bytes"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def service_for(root, calls):
    def prepare(path, directory, *args, **kwargs):
        calls.append(Path(path))
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(RENDITION)
        return target

    return RenditionAdmission(root, cache_factory=lambda directory: RenditionCache(
        directory, budget=4 * LIMIT, job_bytes=LIMIT, prepare=prepare))


def wait_ready(service, src, generation, kind="video"):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if service.request(src, generation, kind) == "ready":
            return
        time.sleep(.01)
    pytest.fail("the local rendition never became ready")


def wait_offer(service, src, generation, key):
    """The first question only schedules the output hash; a later one is answered."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        offered = service.offer(src, generation, key)
        if offered is not None:
            return offered
        time.sleep(.01)
    pytest.fail("the verified rendition was never offered")


def shared_video(tmp_path, data=b"shared source bytes"):
    src = tmp_path / "film.avi"
    src.write_bytes(data)
    return src, worker._generation(src), worker.rendition_key(sha(data), "video")


def test_only_an_already_verified_rendition_is_offered_and_asking_starts_no_work(tmp_path):
    src, generation, key = shared_video(tmp_path)
    calls = []
    service = service_for(tmp_path / "cache", calls)
    try:
        assert service.offer(src, generation, key) is None
        time.sleep(.05)
        assert calls == [] and service.request(src, generation, "video") != "ready"
        wait_ready(service, src, generation)
        offered = wait_offer(service, src, generation, key)
        assert offered == {"key": key, "digest": sha(b"shared source bytes"), "kind": "video",
                           "size": len(RENDITION), "sha256": sha(RENDITION)}
        assert reuse.accept(offered, key=key, kind="video") is not None
        assert service.offer(src, generation, "0" * 64) is None  # another profile or file
        assert service.offer(src, "0" * 64, key) is None          # not this generation
        assert service.offer(src, "not-a-generation", key) is None
        src.write_bytes(b"the shared file changed afterwards")
        assert service.offer(src, generation, key) is None        # stale source: never offered
        assert calls == [src]
    finally:
        service.close()


def test_the_entry_route_answers_the_rendition_question_only_for_a_valid_shared_entry(tmp_path):
    idx, lib = origin(tmp_path, files=1)
    entry = idx.snapshot_page(None, 10, shared_only=True)[0][0]["content_key"]
    asked = []

    def rendition(path, key):
        asked.append((Path(path), key))
        return {"key": key, "size": 7}

    served = lr.Replication(idx, lr.RateLimiter(rate=1000, burst=1000), rendition=rendition)
    wanted = "ab" * 32
    status, body, _ = served.handle("/mesh/library/entry/" + entry, {"revalidate": "1"}, "peer")
    assert status == 200 and "rendition" not in body and asked == []
    status, body, _ = served.handle("/mesh/library/entry/" + entry,
                                    {"revalidate": "1", "rendition": wanted}, "peer")
    assert status == 200 and body["ok"] is True and body["rendition"] == {"key": wanted, "size": 7}
    assert asked == [(Path(lib / "song0.mp3").resolve(), wanted)]
    for malformed in ("AB" * 32, "ab" * 31, "../" + "a" * 61, "1"):
        status, body, _ = served.handle("/mesh/library/entry/" + entry,
                                        {"revalidate": "1", "rendition": malformed}, "peer")
        assert status == 200 and body["rendition"] is None
    assert len(asked) == 1
    status, body, _ = served.handle("/mesh/library/entry/unknown-key",
                                    {"revalidate": "1", "rendition": wanted}, "peer")
    assert status == 404 and "rendition" not in body
    status, body, _ = served.handle("/mesh/library/entry/" + entry, {"rendition": wanted}, "peer")
    assert status == 400 and len(asked) == 1
    (lib / "song0.mp3").write_bytes(b"replaced after indexing, so the key no longer matches")
    status, body, _ = served.handle("/mesh/library/entry/" + entry,
                                    {"revalidate": "1", "rendition": wanted}, "peer")
    assert status == 409 and "rendition" not in body and len(asked) == 1


def test_a_failing_or_absent_rendition_service_never_breaks_entry_revalidation(tmp_path):
    idx, _lib = origin(tmp_path, files=1)
    entry = idx.snapshot_page(None, 10, shared_only=True)[0][0]["content_key"]
    params = {"revalidate": "1", "rendition": "ab" * 32}

    def broken(path, key):
        raise RuntimeError("cache closing")

    limiter = lr.RateLimiter(rate=1000, burst=1000)
    status, body, _ = lr.Replication(idx, limiter, rendition=broken).handle(
        "/mesh/library/entry/" + entry, params, "peer")
    assert status == 200 and body["ok"] is True and body["rendition"] is None
    status, body, _ = lr.Replication(idx, limiter).handle(
        "/mesh/library/entry/" + entry, params, "peer")
    assert status == 200 and "rendition" not in body
    idle = preview_http.Renditions(factory=lambda: pytest.fail("a peer question started the service"))
    assert idle.offer(tmp_path / "lib" / "song0.mp3", "ab" * 32) is None
    assert idle.offer(tmp_path / "missing.mp3", "ab" * 32) is None


def test_the_answering_thread_never_hashes_and_concurrent_questions_hash_once(tmp_path, monkeypatch):
    src, generation, key = shared_video(tmp_path)
    service = service_for(tmp_path / "cache", [])
    hashed, release = [], threading.Event()
    real = portal_local_rendition_cache._verified_sha256

    def recording(path, **kwargs):
        if Path(path).name == "media.mp4":      # the prepared output, not the source
            hashed.append(threading.current_thread())
            assert release.wait(10)
        return real(path, **kwargs)

    try:
        wait_ready(service, src, generation)
        monkeypatch.setattr(portal_local_rendition_cache, "_verified_sha256", recording)
        assert [service.offer(src, generation, key) for _ in range(5)] == [None] * 5
        deadline = time.monotonic() + 10
        while not hashed and time.monotonic() < deadline:
            time.sleep(.01)
        assert len(hashed) == 1 and hashed[0] is not threading.current_thread()
        assert service.offer(src, generation, key) is None and len(hashed) == 1
        release.set()
        assert wait_offer(service, src, generation, key)["sha256"] == sha(RENDITION)
        assert service.offer(src, generation, key)["sha256"] == sha(RENDITION)
        assert len(hashed) == 1                  # remembered: never hashed again
    finally:
        release.set()
        service.close()


def test_a_receipt_recorded_under_another_spelling_of_the_path_is_still_found(tmp_path):
    """The preview route keys its receipt by the queue's path; the mesh route resolves it."""
    src, generation, key = shared_video(tmp_path)
    alias = tmp_path / "via-link"
    alias.symlink_to(tmp_path, target_is_directory=True)
    queued = alias / src.name
    service = service_for(tmp_path / "cache", [])
    try:
        wait_ready(service, queued, generation)
        assert wait_offer(service, src.resolve(), generation, key)["sha256"] == sha(RENDITION)
        other = tmp_path / "other.avi"
        other.write_bytes(b"shared source bytes")  # same content, different file: not this entry
        assert service.offer(other, worker._generation(other), key) is None
    finally:
        service.close()


def test_the_real_http_entry_route_carries_the_rendition_answer(tmp_path):
    from test_room_conformance import RoomHarness

    idx, lib = origin(tmp_path, files=1)
    entry = idx.snapshot_page(None, 10, shared_only=True)[0][0]["content_key"]
    asked = []
    harness = RoomHarness(count=1)
    try:
        harness.server.library_replication = lr.Replication(
            idx, lr.RateLimiter(rate=10, burst=5),
            rendition=lambda path, key: asked.append((Path(path), key)) or {"key": key, "size": 9})
        wanted = "cd" * 32
        status, body, _headers = harness.request(
            "GET", f"/mesh/library/entry/{entry}?revalidate=1&rendition={wanted}")
        assert status == 200 and body["ok"] is True
        assert body["rendition"] == {"key": wanted, "size": 9}
        assert asked == [((lib / "song0.mp3").resolve(), wanted)]
    finally:
        harness.close()


class FakeMesh:
    """One origin node reached through its real replication handler; no sockets."""

    def __init__(self, replication, holders):
        self.replication, self.holders, self.asked = replication, holders, []

    def _peers_with(self, key):
        return list(self.holders)

    def fetcher(self, origin_id, path, params):
        self.asked.append((origin_id, path, dict(params)))
        status, body, _headers = self.replication.handle(path, params, origin_id)
        return status, body


def test_a_second_node_reuses_the_offered_rendition_without_converting_again(tmp_path):
    idx, lib = origin(tmp_path, files=1)
    entry = idx.snapshot_page(None, 10, shared_only=True)[0][0]["content_key"]
    shared = (lib / "song0.mp3").resolve()
    content = shared.read_bytes()
    origin_calls, peer_calls = [], []
    origin_service = service_for(tmp_path / "origin-cache", origin_calls)
    renditions = preview_http.Renditions(factory=lambda: origin_service)
    renditions.get(create=True)
    mesh = FakeMesh(lr.Replication(idx, lr.RateLimiter(rate=1000, burst=1000),
                                   rendition=renditions.offer), ["origin-node"])
    copy = tmp_path / "peer-copy.mp3"       # the second node holds the same content itself
    copy.write_bytes(content)
    generation, digest = worker._generation(copy), sha(content)

    def peer_prepare(path, directory, *args, **kwargs):
        peer_calls.append(Path(path))
        pytest.fail("the second node converted although a verified rendition was offered")

    peer_cache = RenditionCache(tmp_path / "peer-cache", budget=4 * LIMIT, job_bytes=LIMIT,
                                prepare=peer_prepare)
    fetched = []

    def fetch(origin_id, claim):
        # Stands in for the existing authorised verified transfer: the origin's own bytes.
        with origin_service.lease(shared, worker._generation(shared), "video") as hit:
            assert hit is not None
            target = tmp_path / f"download-{len(fetched)}.bin"
            shutil.copyfile(hit[0], target)
        fetched.append((origin_id, claim.sha256, claim.size))
        return target

    try:
        # Before the origin has prepared anything there is nothing to reuse.
        assert reuse.peer_rendition(mesh, peer_cache, copy, generation, digest, "video",
                                    content_key=entry, fetch=fetch) is False
        assert fetched == [] and origin_calls == []
        wait_ready(origin_service, shared, worker._generation(shared))
        wait_offer(origin_service, shared, worker._generation(shared),
                   worker.rendition_key(digest, "video"))
        assert reuse.peer_rendition(mesh, peer_cache, copy, generation, digest, "video",
                                    content_key=entry, fetch=fetch) is True
        assert fetched == [("origin-node", sha(RENDITION), len(RENDITION))]
        assert mesh.asked[-1][2] == {"revalidate": "1",
                                     "rendition": worker.rendition_key(digest, "video")}
        assert peer_cache.request(copy, generation, digest, "video") == "ready"
        with peer_cache.lease(copy, generation, digest, "video") as hit:
            assert hit is not None and hit[0].read_bytes() == RENDITION
        assert peer_calls == [] and origin_calls == [shared]
    finally:
        peer_cache.close()
        renditions.close()
