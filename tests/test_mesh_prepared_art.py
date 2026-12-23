"""Mesh artwork is content-keyed, share-fenced and never remotely decoded."""
from types import SimpleNamespace

import fingerprint
import mesh_prepared_art as mesh
import portal_cover as pc
from portal_cover_cache import PreparedCoverCache

JPEG = b"\xff\xd8\xfffixture\xff\xd9"


def fixture(tmp_path):
    path = tmp_path / "Film.2020.mkv"
    path.write_bytes(b"media")
    key = fingerprint.quick_hash(path)
    return path, key, pc.Cover(path, "Film", 2020, False, False)


def index_for(path, key):
    return SimpleNamespace(resolve_path=lambda k: path if k == key else None,
                           revalidate=lambda k: (5, 1) if fingerprint.quick_hash(path) == k else None)


def test_shared_named_art_only_and_revocation(tmp_path):
    path, key, _ = fixture(tmp_path)
    cache = PreparedCoverCache(tmp_path / "cache")
    index = index_for(path, key)
    (tmp_path / "folder.jpg").write_bytes(JPEG)
    assert mesh.shared_artwork(index, key, {"kind": "video"}, cache=cache) is None
    path.with_suffix(".jpg").write_bytes(JPEG)
    payload = mesh.shared_artwork(index, key, {"kind": "video"}, cache=cache)
    assert mesh.decode_artwork(payload) == pc.Art(JPEG, "image/jpeg")
    assert mesh.shared_artwork(index, key, {"kind": "music"}, cache=cache) is None
    index.revalidate = lambda k: None
    assert mesh.shared_artwork(index, key, {"kind": "video"}, cache=cache) is None


def test_cached_generation_no_decode_on_peer_request(tmp_path):
    path, key, cover = fixture(tmp_path)
    cache = PreparedCoverCache(tmp_path / "cache", generate=lambda c: pc.Art(JPEG, "image/jpeg"))
    assert cache.resolve(cover) == pc.Art(JPEG, "image/jpeg")
    index = index_for(path, key)
    cache._generate = lambda c: (_ for _ in ()).throw(AssertionError("remote decode"))
    payload = mesh.shared_artwork(index, key, {"kind": "video"}, cache=cache)
    assert mesh.decode_artwork(payload) == pc.Art(JPEG, "image/jpeg")
    path.write_bytes(b"replacement")
    assert mesh.shared_artwork(index, key, {"kind": "video"}, cache=cache) is None


def test_failover_integrity_exact_key_and_cancellation(tmp_path):
    path, key, cover = fixture(tmp_path)
    path.with_suffix(".jpg").write_bytes(JPEG)
    payload = mesh.shared_artwork(index_for(path, key), key, {"kind": "video"}, cache=object())
    assert mesh.decode_artwork({**payload, "sha256": "wrong"}) is None
    assert mesh.decode_artwork({**payload, "mime": "text/html"}) is None
    assert mesh.decode_artwork({**payload, "data": "!"}) is None
    calls = []
    def fetch(origin, route, params):
        calls.append((origin, route, params))
        return (404, {}) if origin == "gone" else (200, {"ok": True, "artwork": payload})
    peer = SimpleNamespace(_peers_with=lambda k: ["gone", "good", "unused"] if k == key else [], fetcher=fetch)
    assert mesh.peer_artwork(peer, cover) == pc.Art(JPEG, "image/jpeg")
    assert [c[0] for c in calls] == ["gone", "good"]
    assert all(c[1].endswith(key) and c[2] == {"revalidate": "1", "artwork": "1"} for c in calls)
    assert mesh.peer_artwork(peer, cover, lambda: True) is None


def test_remote_before_generation_but_not_persisted(tmp_path):
    _, _, cover = fixture(tmp_path)
    calls = []
    cache = PreparedCoverCache(tmp_path / "cache", generate=lambda c: calls.append(c))
    assert cache.resolve(cover, peer_art=lambda c: pc.Art(JPEG, "image/jpeg")) == pc.Art(JPEG, "image/jpeg")
    assert not calls and cache.cached_generated(cover) is None
    assert cache.resolve(cover, peer_art=lambda c: None) is None and len(calls) == 1
