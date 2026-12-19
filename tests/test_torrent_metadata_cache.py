import hashlib

from torrent_metadata_cache import MetadataCache

INFO = b"d4:name3:abce"
HASH = hashlib.sha1(INFO).hexdigest()


def test_hit_miss_and_invalid_hash():
    cache = MetadataCache()
    assert cache.resolve("nothex", lambda h: INFO) is None
    assert cache.get(HASH) is None
    assert cache.resolve(HASH.upper(), lambda h: INFO) == INFO
    assert cache.get(HASH) == INFO


def test_unverified_metadata_rejected():
    cache = MetadataCache()
    assert cache.resolve(HASH, lambda h: b"tampered") is None
    assert cache.get(HASH) is None


def test_concurrent_request_joins_inflight_fetch():
    cache, calls, joined = MetadataCache(), [], []

    def fetch(h):
        calls.append(h)
        joined.append(cache.resolve(HASH, fetch, wait=0))
        return INFO

    assert cache.resolve(HASH, fetch) == INFO
    assert calls == [HASH] and joined == [None]
    assert cache.resolve(HASH, fetch) == INFO and len(calls) == 1


def test_eviction_bound():
    cache = MetadataCache(size=1)
    other = b"d4:name3:xyze"
    cache.resolve(HASH, lambda h: INFO)
    cache.resolve(hashlib.sha1(other).hexdigest(), lambda h: other)
    assert cache.get(HASH) is None


def test_peers_expire_with_provenance():
    now = [0.0]
    cache = MetadataCache(peer_ttl=10, clock=lambda: now[0])
    cache.observe_peers(HASH, [("1.2.3.4", 6881)], "tracker")
    assert cache.peers(HASH)[0]["provenance"] == "tracker"
    now[0] = 10
    assert cache.peers(HASH) == []
    assert cache.observe_peers("bad", [("1.2.3.4", 1)], "x") == 0
