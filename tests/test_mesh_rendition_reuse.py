"""Authorised verified rendition reuse across mesh nodes (#5065).

The oracle is independent of the production offer/adopt code: a peer output is
reused only when its exact bytes and the exact source generation are still
current, and a conflicting, stale, partial or unauthorised claim must fall back
to local preparation with nothing recorded.
"""
import hashlib
from pathlib import Path
import time



import mesh_rendition_reuse as reuse
import portal_local_rendition as worker
from portal_local_rendition_cache import RenditionCache

LIMIT = 2 * 1024**2
PEER_BYTES = b"peer rendition bytes"


def source(root, name="one.avi", content=b"source bytes"):
    path = root / name
    path.write_bytes(content)
    return path, worker._generation(path), hashlib.sha256(content).hexdigest(), "video"


def make_cache(root, prepared=b"complete rendition", calls=None):
    calls = [] if calls is None else calls

    def prepare(path, directory, kind, generation, **kwargs):
        calls.append(Path(path))
        job = Path(directory) / "local-rendition-fixture"
        job.mkdir()
        out = job / "media.mp4"
        out.write_bytes(prepared)
        return out

    cache = RenditionCache(root / "cache", budget=4 * LIMIT, job_bytes=LIMIT, prepare=prepare)
    return cache, calls


def ready(cache, args):
    # Event-driven in spirit: the worker is a real thread, so allow a generous
    # bound that only a genuinely stuck worker (not host load) can exhaust.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if cache.request(*args) == "ready":
            return True
        time.sleep(.02)
    return False




def sha(data):
    return hashlib.sha256(data).hexdigest()


def test_offer_requires_a_currently_verified_rendition(tmp_path):
    src, gen, digest, kind = source(tmp_path)
    cache, _calls = make_cache(tmp_path)
    try:
        assert reuse.offer(cache, src, gen, digest, kind) is None
        assert cache.request(src, gen, digest, kind) == "pending"
        assert ready(cache, (src, gen, digest, kind))
        payload = reuse.offer(cache, src, gen, digest, kind)
        assert payload == {"key": worker.rendition_key(digest, kind), "digest": digest,
                           "kind": kind, "size": len(b"complete rendition"),
                           "sha256": sha(b"complete rendition")}
        assert "path" not in payload and str(tmp_path) not in repr(payload)
        assert reuse.offer(cache, src, gen, digest, "audio") is None
    finally:
        cache.close()


def test_offer_withholds_a_stale_source(tmp_path):
    src, gen, digest, kind = source(tmp_path)
    cache, _calls = make_cache(tmp_path)
    try:
        assert cache.request(src, gen, digest, kind) == "pending"
        assert ready(cache, (src, gen, digest, kind))
        assert reuse.offer(cache, src, gen, digest, kind) is not None
        src.write_bytes(b"source replaced after verification")
        assert reuse.offer(cache, src, gen, digest, kind) is None
    finally:
        cache.close()


def test_offer_withholds_a_changed_output(tmp_path):
    src, gen, digest, kind = source(tmp_path)
    cache, _calls = make_cache(tmp_path)
    try:
        assert cache.request(src, gen, digest, kind) == "pending"
        assert ready(cache, (src, gen, digest, kind))
        assert reuse.offer(cache, src, gen, digest, kind) is not None
        with cache.lease(src, gen, digest, kind) as hit:
            assert hit is not None
            hit[0].write_bytes(b"changed after verification")
        assert reuse.offer(cache, src, gen, digest, kind) is None
    finally:
        cache.close()




def test_adopt_publishes_a_peer_output_without_reconverting(tmp_path):
    src, gen, digest, kind = source(tmp_path)
    cache, calls = make_cache(tmp_path)
    peer = tmp_path / "peer-download.bin"
    peer.write_bytes(PEER_BYTES)
    try:
        assert reuse.adopt(cache, src, gen, digest, kind, path=peer, size=len(PEER_BYTES),
                           sha256=sha(PEER_BYTES))
        assert not peer.exists()          # the cache owns the adopted output
        assert cache.request(src, gen, digest, kind) == "ready"
        assert calls == []                # no local conversion happened
        with cache.lease(src, gen, digest, kind) as hit:
            assert hit is not None and hit[0].read_bytes() == PEER_BYTES
        assert reuse.offer(cache, src, gen, digest, kind)["sha256"] == sha(PEER_BYTES)
    finally:
        cache.close()


def test_adopted_identity_survives_restart(tmp_path):
    src, gen, digest, kind = source(tmp_path)
    cache, calls = make_cache(tmp_path)
    peer = tmp_path / "peer-download.bin"
    peer.write_bytes(PEER_BYTES)
    try:
        assert reuse.adopt(cache, src, gen, digest, kind, path=peer, size=len(PEER_BYTES),
                           sha256=sha(PEER_BYTES))
    finally:
        cache.close()
    restarted, _calls = make_cache(tmp_path, calls=calls)
    try:
        assert restarted.request(src, gen, digest, kind) == "ready"
        assert calls == []
        assert reuse.offer(restarted, src, gen, digest, kind)["sha256"] == sha(PEER_BYTES)
    finally:
        restarted.close()


def test_adopt_refuses_conflicting_stale_or_oversized_input(tmp_path):
    src, gen, digest, kind = source(tmp_path)
    cache, calls = make_cache(tmp_path)
    wrong = tmp_path / "wrong.bin"
    wrong.write_bytes(b"not the offered bytes")
    try:
        # Conflicting hash: nothing is recorded and the caller prepares locally.
        assert reuse.adopt(cache, src, gen, digest, kind, path=wrong,
                           size=len(wrong.read_bytes()),
                           sha256=sha(PEER_BYTES)) is False
        assert wrong.exists() and cache.request(src, gen, digest, kind) == "pending"
        assert ready(cache, (src, gen, digest, kind))
        assert calls == [src]
        assert reuse.offer(cache, src, gen, digest, kind)["sha256"] == sha(b"complete rendition")
    finally:
        cache.close()

    stale = tmp_path / "stale.bin"
    stale.write_bytes(PEER_BYTES)
    fresh, _calls = make_cache(tmp_path / "other")
    try:
        assert reuse.adopt(fresh, src, "0" * 64, digest, kind, path=stale,
                           size=len(PEER_BYTES), sha256=sha(PEER_BYTES)) is False
        assert reuse.adopt(fresh, src, gen, digest, kind, path=stale,
                           size=LIMIT + 1, sha256=sha(PEER_BYTES)) is False
        assert reuse.adopt(fresh, src, gen, digest, kind, path=stale,
                           size=len(PEER_BYTES), sha256="") is False
        assert reuse.adopt(fresh, src, gen, digest, kind, path=tmp_path / "absent.bin",
                           size=len(PEER_BYTES), sha256=sha(PEER_BYTES)) is False
        assert reuse.adopt(fresh, src, gen, digest, kind, path=stale,
                           size=len(PEER_BYTES), sha256=sha(PEER_BYTES),
                           cancelled=lambda: True) is False
        assert stale.exists() and fresh.request(src, gen, digest, kind) == "pending"
    finally:
        fresh.close()


class _Mesh:
    """Fake authorised peer view: holders of one exact content key only."""

    def __init__(self, peers, replies, content_key="qh:" + "a" * 32):
        self.content_key = content_key
        self._peers = peers
        self._replies = replies
        self.asked = []

    def _peers_with(self, key):
        assert key == self.content_key
        return list(self._peers)

    def fetcher(self, origin, path, params):
        self.asked.append((origin, path, dict(params)))
        reply = self._replies.get(origin)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _claim_payload(cache, src, gen, digest, kind):
    payload = reuse.offer(cache, src, gen, digest, kind)
    return {k: payload[k] for k in ("key", "digest", "kind", "size", "sha256")}


def test_accept_rejects_malformed_conflicting_and_oversized_claims(tmp_path):
    _src, _gen, digest, kind = source(tmp_path)
    key = worker.rendition_key(digest, kind)
    good = {"key": key, "digest": digest, "kind": kind, "size": len(PEER_BYTES),
            "sha256": sha(PEER_BYTES)}
    assert reuse.accept(good, key=key, kind=kind) == reuse.Offer(
        key=key, digest=digest, size=len(PEER_BYTES), sha256=sha(PEER_BYTES))
    other = worker.rendition_key(digest, "audio")
    rejected = [
        None, [], "claim",
        {**good, "key": other},
        {**good, "kind": "audio"},
        {**good, "digest": "not-a-digest"},
        {**good, "sha256": sha(PEER_BYTES).upper()},
        {**good, "size": 0},
        {**good, "size": -1},
        {**good, "size": True},
        {**good, "size": LIMIT + 1},
        {k: v for k, v in good.items() if k != "sha256"},
    ]
    for payload in rejected:
        assert reuse.accept(payload, key=key, kind=kind, max_bytes=LIMIT) is None, payload
    assert reuse.accept(good, key=other, kind=kind) is None
    assert reuse.accept(good, key="", kind=kind) is None


def _peer_setup(tmp_path):
    """A verifying node with an offer published by a peer, plus a fake transfer."""
    src, gen, digest, kind = source(tmp_path)
    peer_cache, _calls = make_cache(tmp_path / "peer")
    assert peer_cache.request(src, gen, digest, kind) == "pending"
    assert ready(peer_cache, (src, gen, digest, kind))
    payload = _claim_payload(peer_cache, src, gen, digest, kind)
    return src, gen, digest, kind, payload, peer_cache


def _transfer(root, *, data=b"complete rendition"):
    def fetch(origin, claim):
        assert claim.size == len(data)
        target = root / f"received-{origin}.bin"
        target.write_bytes(data)
        return target
    return fetch


def test_peer_rendition_adopts_a_valid_offer_without_converting(tmp_path):
    src, gen, digest, kind, payload, peer_cache = _peer_setup(tmp_path)
    mesh = _Mesh(["192.168.1.9"], {"192.168.1.9": (200, {"ok": True, "rendition": {
        k: v for k, v in payload.items() if k != "root"}})})
    cache, calls = make_cache(tmp_path / "local")
    try:
        assert reuse.peer_rendition(mesh, cache, src, gen, digest, kind,
                                    content_key=mesh.content_key,
                                    fetch=_transfer(tmp_path)) is True
        assert cache.request(src, gen, digest, kind) == "ready"
        assert calls == []
        assert mesh.asked[0][1] == "/mesh/library/entry/" + mesh.content_key
        assert mesh.asked[0][2] == {"revalidate": "1", "rendition": payload["key"]}
    finally:
        cache.close()
        peer_cache.close()


def test_peer_rendition_falls_back_locally_on_refusal_malformed_or_failure(tmp_path):
    src, gen, digest, kind, payload, peer_cache = _peer_setup(tmp_path)
    claim = {k: v for k, v in payload.items()}
    cases = [
        ({"192.168.1.9": (404, {"error": "entry unavailable"})}, False),
        ({"192.168.1.9": (200, {"ok": True, "rendition": {**claim, "sha256": "0" * 64}})}, False),
        ({"192.168.1.9": (200, {"ok": True, "rendition": {**claim, "size": LIMIT + 1}})}, False),
        ({"192.168.1.9": (200, {"ok": True})}, False),
        ({"192.168.1.9": ConnectionError("peer gone")}, False),
    ]
    try:
        for index, (replies, expected) in enumerate(cases):
            mesh = _Mesh(["192.168.1.9"], replies)
            cache, calls = make_cache(tmp_path / f"local{index}")
            try:
                fetched = []
                def fetch(origin, claim, _fetched=fetched):
                    _fetched.append(origin)
                    return tmp_path / "never.bin"
                assert reuse.peer_rendition(mesh, cache, src, gen, digest, kind,
                                            content_key=mesh.content_key,
                                            fetch=fetch) is expected
                if expected is False:
                    # Nothing is recorded: the caller still prepares locally.
                    assert cache.request(src, gen, digest, kind) == "pending"
                    assert ready(cache, (src, gen, digest, kind))
                    assert calls == [src]
            finally:
                cache.close()
    finally:
        peer_cache.close()


def test_peer_rendition_discards_a_mismatching_transfer(tmp_path):
    src, gen, digest, kind, payload, peer_cache = _peer_setup(tmp_path)
    body = {k: v for k, v in payload.items() if k != "root"}
    mesh = _Mesh(["192.168.1.9"], {"192.168.1.9": (200, {"ok": True, "rendition": body})})
    cache, calls = make_cache(tmp_path / "local")
    try:
        received = tmp_path / "received.bin"
        assert reuse.peer_rendition(
            mesh, cache, src, gen, digest, kind, content_key=mesh.content_key,
            fetch=lambda origin, claim: (received.write_bytes(b"corrupted bytes"), received)[1],
        ) is False
        assert not received.exists()          # a rejected transfer is not left behind
        assert cache.request(src, gen, digest, kind) == "pending"
        assert ready(cache, (src, gen, digest, kind))
        assert calls == [src]
    finally:
        cache.close()
        peer_cache.close()


def test_peer_rendition_stops_on_cancellation_deadline_and_unknown_identity(tmp_path):
    src, gen, digest, kind, payload, peer_cache = _peer_setup(tmp_path)
    body = {k: v for k, v in payload.items() if k != "root"}
    mesh = _Mesh(["192.168.1.9"], {"192.168.1.9": (200, {"ok": True, "rendition": body})})
    cache, _calls = make_cache(tmp_path / "local")
    ticks = iter([0.0, 0.0, 10.0, 10.0, 10.0, 10.0])
    try:
        assert reuse.peer_rendition(mesh, cache, src, gen, digest, kind,
                                    content_key=mesh.content_key,
                                    fetch=lambda origin, claim: tmp_path / "x.bin",
                                    cancelled=lambda: True) is False
        assert reuse.peer_rendition(mesh, cache, src, gen, digest, kind,
                                    content_key=mesh.content_key,
                                    fetch=lambda origin, claim: tmp_path / "x.bin",
                                    deadline_s=1.0, clock=lambda: next(ticks)) is False
        assert reuse.peer_rendition(None, cache, src, gen, digest, kind,
                                    content_key=mesh.content_key,
                                    fetch=lambda origin, claim: tmp_path / "x.bin") is False
        assert reuse.peer_rendition(mesh, cache, src, gen, "not-a-digest", kind,
                                    content_key=mesh.content_key,
                                    fetch=lambda origin, claim: tmp_path / "x.bin") is False
        assert cache.request(src, gen, digest, kind) == "pending"
    finally:
        cache.close()
        peer_cache.close()

