"""#5149: verified sequential chunk failover between media replicas (pure, synthetic)."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from replica_failover import Replica, fetch_chunk, fetch_range  # noqa: E402

DATA = bytes(range(256)) * 40  # 10240 bytes
CHUNK = 4096
DIGESTS = [hashlib.sha256(DATA[i:i + CHUNK]).hexdigest()
           for i in range(0, len(DATA), CHUNK)]
NOW = 1000.0


def rep(node, **kw):
    base = dict(node_id=node, generation="g1", size=len(DATA), grant_expires_at=NOW + 60)
    base.update(kw)
    return Replica(**base)


class Net:
    def __init__(self, blobs):
        self.blobs = blobs
        self.calls = []

    def __call__(self, replica, offset, length):
        self.calls.append(replica.node_id)
        blob = self.blobs[replica.node_id]
        if isinstance(blob, Exception):
            raise blob
        return blob[offset:offset + length]


def chunk(replicas, net, index=0, **kw):
    off = index * CHUNK
    return fetch_chunk(replicas, generation="g1", size=len(DATA), offset=off,
                       length=min(CHUNK, len(DATA) - off),
                       expected_sha256=DIGESTS[index], fetch=net, now=NOW, **kw)


def test_dead_first_replica_fails_over_to_identical_bytes():
    net = Net({"a": ConnectionError("gone"), "b": DATA})
    r = chunk([rep("a"), rep("b")], net)
    assert r.ok and r.data == DATA[:CHUNK] and r.source == "b"
    assert net.calls == ["a", "b"]


def test_same_length_different_content_is_rejected_and_never_exposed():
    net = Net({"a": b"\x00" * len(DATA), "b": DATA})
    r = chunk([rep("a"), rep("b")], net)
    assert r.ok and r.source == "b" and r.data == DATA[:CHUNK]
    only = chunk([rep("a")], Net({"a": b"\x00" * len(DATA)}))
    assert not only.ok and only.data == b"" and only.reason == "no_verified_replica"


def test_expired_grant_wrong_generation_wrong_size_skipped_without_fetch():
    net = Net({"a": DATA, "b": DATA, "c": DATA, "d": DATA})
    r = chunk([rep("a", grant_expires_at=NOW), rep("b", generation="g2"),
               rep("c", size=len(DATA) + 1), rep("d")], net)
    assert r.ok and r.source == "d" and net.calls == ["d"]


def test_truncation_and_stall_fail_over():
    net = Net({"a": DATA[:100], "b": TimeoutError("stall"), "c": DATA})
    r = chunk([rep("a"), rep("b"), rep("c")], net)
    assert r.ok and r.source == "c" and net.calls == ["a", "b", "c"]


def test_attempts_are_bounded():
    net = Net({n: ConnectionError("x") for n in "abcde"})
    r = chunk([rep(n) for n in "abcde"], net, max_attempts=2)
    assert not r.ok and r.reason == "attempts_exhausted" and net.calls == ["a", "b"]


def test_no_replicas_stops_truthfully():
    r = chunk([], Net({}))
    assert not r.ok and r.reason == "no_verified_replica" and r.attempts == 0


def test_range_assembles_exact_bytes_and_prefers_last_good_source():
    net = Net({"a": ConnectionError("gone"), "b": DATA})
    r = fetch_range([rep("a"), rep("b")], generation="g1", size=len(DATA),
                    chunk_size=CHUNK, chunk_sha256=DIGESTS, fetch=net, now=NOW)
    assert r.ok and r.data == DATA
    assert net.calls == ["a", "b", "b", "b"]  # a retried never after failing once


def test_range_stops_at_first_unverifiable_chunk_with_only_verified_prefix():
    bad = DATA[:CHUNK] + b"\x00" * (len(DATA) - CHUNK)
    r = fetch_range([rep("a")], generation="g1", size=len(DATA), chunk_size=CHUNK,
                    chunk_sha256=DIGESTS, fetch=Net({"a": bad}), now=NOW)
    assert not r.ok and r.data == DATA[:CHUNK] and r.reason == "no_verified_replica"
    assert r.failed_chunk == 1
