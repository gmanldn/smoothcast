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


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_persistence_survives_restart_and_reverifies(tmp_path):
    first = MetadataCache(persist_dir=tmp_path)
    assert first.resolve(HASH, lambda h: INFO) == INFO
    assert not list(tmp_path.glob("*.tmp"))
    second = MetadataCache(persist_dir=tmp_path)
    assert second.get(HASH) == INFO
    assert second.snapshot()["disk_hits"] == 1


def test_corrupt_disk_entry_dropped(tmp_path):
    (tmp_path / (HASH + ".info")).write_bytes(b"tampered")
    cache = MetadataCache(persist_dir=tmp_path)
    assert cache.get(HASH) is None
    assert not (tmp_path / (HASH + ".info")).exists()
    assert cache.snapshot()["disk_dropped"] == 1


def test_disk_entries_bounded(tmp_path):
    cache = MetadataCache(persist_dir=tmp_path, max_disk=2)
    for i in range(4):
        info = b"d1:ai%dee" % i
        cache.resolve(hashlib.sha1(info).hexdigest(), lambda h, info=info: info)
    assert len(list(tmp_path.glob("*.info"))) == 2


def test_latency_counters_with_fake_clock():
    clock = FakeClock()
    cache = MetadataCache(clock=clock)

    def fetch(h):
        clock.now += 0.25
        return INFO

    cache.resolve(HASH, fetch)
    cache.resolve(HASH, fetch)
    cache.resolve(HASH, lambda h: b"bad")
    snap = cache.snapshot()
    assert (snap["hits"], snap["misses"], snap["resolves"]) == (2, 1, 1)
    assert snap["resolve_ms_last"] == 250.0 and snap["resolve_ms_max"] == 250.0
    assert snap["resolve_ms_avg"] == 250.0 and snap["resolve_failures"] == 0


def test_mesh_gate_default_deny_and_authorised_serve():
    from torrent_metadata_cache import PeerAuth
    cache = MetadataCache()
    assert cache.resolve(HASH, lambda h: INFO) == INFO
    member = PeerAuth("p1", authenticated=True, room_member=True)
    assert cache.serve(HASH, member) == INFO
    for bad in (PeerAuth(), PeerAuth("p2", room_member=True),
                PeerAuth("p3", authenticated=True),
                PeerAuth("p4", authenticated=True, room_member=True, blocked=True), None):
        assert cache.serve(HASH, bad) is None
    assert cache.snapshot()["denied"] == 5


def test_mesh_gate_contribute_requires_auth_and_verification():
    from torrent_metadata_cache import PeerAuth
    cache = MetadataCache()
    guest = PeerAuth("guest", authenticated=True, room_member=True)
    assert not cache.contribute(HASH, INFO, PeerAuth("x"))
    assert cache.get(HASH) is None
    assert not cache.contribute(HASH, b"tampered", guest)
    assert cache.contribute(HASH, INFO, guest)
    assert cache.get(HASH) == INFO


def test_mesh_gate_injected_policy_and_failure_denies():
    from torrent_metadata_cache import PeerAuth
    seen = []

    def allow_one(peer, infohash):
        seen.append((peer.peer_id, infohash))
        return infohash == HASH

    def boom(peer, infohash):
        raise RuntimeError("policy down")

    peer = PeerAuth("p")
    cache = MetadataCache(gate=allow_one)
    assert cache.contribute(HASH, INFO, peer)
    assert cache.serve(HASH, peer) == INFO and seen[-1] == ("p", HASH)
    assert MetadataCache(gate=boom).contribute(HASH, INFO, peer) is False
