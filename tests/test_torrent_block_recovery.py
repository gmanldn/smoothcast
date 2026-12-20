import hashlib

import pytest

from src.torrent_block_recovery import DiskReadBudget, PieceRecovery, make_verifier

GOOD = bytes(range(256)) * 4  # 1024 bytes
SHA = hashlib.sha1(GOOD).digest()


def check(d):
    return hashlib.sha1(d).digest() == SHA


def fill(r, plan):
    for peer, blk, data in plan:
        assert r.request(peer, blk)
        assert r.receive(peer, blk, data) == "ok"


def blk(data, i):
    return data[i * 256:(i + 1) * 256]


def test_clean_piece_verifies():
    r = PieceRecovery(1024, 256)
    fill(r, [("a", i, blk(GOOD, i)) for i in range(4)])
    st, data = r.verify(check)
    assert st == "ok" and data == GOOD and not r.quarantined


def test_unsolicited_and_out_of_range_rejected():
    r = PieceRecovery(1024, 256)
    assert r.receive("a", 0, b"x" * 256) == "unsolicited"
    assert r.receive("a", 9, b"x") == "out-of-range"
    r.request("a", 0)
    assert r.receive("b", 0, b"x" * 256) == "unsolicited"
    assert r.receive("a", 0, b"short") == "bad-length"
    assert r.verify(check) == ("incomplete", None)


def test_sole_contributor_corrupt_is_quarantined():
    r = PieceRecovery(1024, 256)
    bad = bytearray(GOOD)
    bad[0] ^= 1
    fill(r, [("a", i, blk(bytes(bad), i)) for i in range(4)])
    assert r.verify(check) == ("retry", None)
    assert r.quarantined == {"a"} and not r.request("a", 0)


def test_mixed_failure_blames_only_evidenced_peer_after_refetch():
    r = PieceRecovery(1024, 256)
    bad = bytearray(GOOD)
    bad[300] ^= 1
    fill(r, [("a", 0, blk(GOOD, 0)), ("b", 1, blk(bytes(bad), 1)),
             ("a", 2, blk(GOOD, 2)), ("a", 3, blk(GOOD, 3))])
    assert r.verify(check) == ("retry", None)
    assert not r.quarantined  # no evidence yet
    assert r.preferred_peers(["a", "b", "c"]) == ["c", "a", "b"]
    fill(r, [("c", i, blk(GOOD, i)) for i in range(4)])
    st, data = r.verify(check)
    assert st == "ok" and data == GOOD and r.quarantined == {"b"}


def test_attempts_bounded():
    r = PieceRecovery(1024, 256, max_attempts=2)
    for n, peers in enumerate((("a", "b"), ("c", "d"))):
        fill(r, [(peers[i % 2], i, b"z" * 256) for i in range(4)])
        st, _ = r.verify(check)
    assert st == "failed" and not r.quarantined


def test_resource_bounds_and_cancel():
    r = PieceRecovery(1024, 256, max_inflight_bytes=512, max_peer_queue=1)
    assert r.request("a", 0)
    assert not r.request("a", 1)  # peer queue
    assert r.request("b", 1)
    assert not r.request("c", 2)  # inflight bytes
    r.cancel("a")
    assert r.receive("a", 0, b"x" * 256) == "unsolicited"
    assert r.request("c", 2)


def test_duplicate_block_and_late_cancel_race_rejected():
    r = PieceRecovery(1024, 256)
    assert r.request("a", 0) and not r.request("b", 0)  # one owner per block
    assert r.receive("a", 0, blk(GOOD, 0)) == "ok"
    assert r.receive("a", 0, blk(GOOD, 0)) == "unsolicited"  # replay
    assert not r.request("b", 0)  # already received


def test_repeated_corrupt_piece_quarantines_then_fails_within_bound():
    r = PieceRecovery(1024, 256, max_attempts=2)
    st = ""
    for peer in ("a", "b"):
        fill(r, [(peer, i, b"z" * 256) for i in range(4)])
        st, data = r.verify(check)
        assert data is None
    assert st == "failed" and r.quarantined == {"a", "b"}
    assert r.inflight_bytes == 0 and not r.request("a", 0)


def test_make_verifier_v1_v2_and_bad_length():
    v1 = make_verifier(hashlib.sha1(GOOD).digest())
    v2 = make_verifier(hashlib.sha256(GOOD).digest())
    assert v1(GOOD) and v2(GOOD) and not v1(GOOD[:-1]) and not v2(b"z" * 1024)
    with pytest.raises(ValueError):
        make_verifier(b"short")


def test_restart_resume_discards_partial_and_refetches_whole_piece():
    r = PieceRecovery(1024, 256)
    fill(r, [("a", 0, blk(GOOD, 0)), ("a", 1, blk(GOOD, 1))])
    assert r.request("a", 2)  # in flight when the process dies
    r = PieceRecovery(1024, 256)  # restart: no state survives
    assert r.verify(make_verifier(SHA)) == ("incomplete", None) and r.inflight_bytes == 0
    assert r.receive("a", 2, blk(GOOD, 2)) == "unsolicited"  # stale reply
    fill(r, [("b", i, blk(GOOD, i)) for i in range(4)])
    assert r.verify(make_verifier(SHA)) == ("ok", GOOD)


def test_slow_peer_bounded_and_release_frees_budget():
    r = PieceRecovery(1024, 256, max_inflight_bytes=512)
    assert r.request("slow", 0) and r.request("slow", 1) and not r.request("slow", 2)
    assert r.inflight_bytes == 512
    r.cancel("slow")  # timeout
    assert r.inflight_bytes == 0 and r.request("fast", 0)


def test_recover_piece_refetches_from_other_peer_and_isolates_bad():
    from src.torrent_block_recovery import recover_piece
    good = bytes(range(256)) * 128
    bad = bytes(len(good))
    store = {"bad": bad, "ok": good}
    data, isolated = recover_piece(
        len(good), ["bad", "ok"], lambda p, b: store[p][b * 16384:(b + 1) * 16384],
        make_verifier(hashlib.sha1(good).digest()))
    assert data == good and isolated == {"bad"}


def test_recover_piece_gives_up_when_all_peers_bad():
    from src.torrent_block_recovery import recover_piece
    data, isolated = recover_piece(
        16384, ["a"], lambda p, b: bytes(16384), make_verifier(hashlib.sha1(b"x").digest()))
    assert data is None and isolated == {"a"}


def test_verified_container_duration_recover_hook_default_unchanged():
    from pathlib import Path
    from src import link_acquisition as la
    piece = b"z" * 100
    m = la.TorrentMedia(b"", Path("a.mp4"), 0, 100, 0, 100, 100, hashlib.sha1(piece).digest())
    calls = []
    assert la.verified_container_duration(m, lambda s, c: b"q" * c) is None
    assert la.verified_container_duration(
        m, lambda s, c: b"q" * c, recover=lambda *a: calls.append(a) or piece) is None
    assert calls == [(0, 100, hashlib.sha1(piece).digest())]


def test_verified_container_duration_survives_a_raising_recover_hook():
    from pathlib import Path
    from src import link_acquisition as la
    piece = b"z" * 100
    m = la.TorrentMedia(b"", Path("a.mp4"), 0, 100, 0, 100, 100, hashlib.sha1(piece).digest())

    def boom(*_args):
        raise OSError("peer fetch failed")

    assert la.verified_container_duration(m, lambda s, c: b"q" * c, recover=boom) is None


def test_repeated_protocol_violations_quarantine_only_the_offender():
    r = PieceRecovery(1024, 256, max_violations=3)
    assert r.request("good", 0)
    for _ in range(2):
        assert r.receive("spam", 9, b"x") == "out-of-range"
    assert "spam" not in r.quarantined
    assert r.receive("spam", 1, b"x") == "unsolicited"
    assert r.quarantined == {"spam"} and not r.request("spam", 2)
    assert r.receive("good", 0, blk(GOOD, 0)) == "ok"


def test_disk_read_budget_bounds_and_releases():
    b = DiskReadBudget(100)
    assert b.acquire(60) and not b.acquire(41) and not b.acquire(0)
    assert b.acquire(40) and b.used == 100
    b.release(60)
    b.release(1000)  # over-release never goes negative
    assert b.used == 0 and b.acquire(100)
    with pytest.raises(ValueError):
        DiskReadBudget(0)
