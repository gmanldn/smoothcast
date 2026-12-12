"""Progressive publication must never claim an unprepared or stale range."""
from dataclasses import replace

import pytest

from portal_local_progressive import Fragment, Publication, playlist

GEN = "a"*64
OTHER = "b"*64


def fragment(sequence=0, start=0, end=1000, size=10, digest="c"*64):
    return Fragment(sequence, start, end, size, digest)


def ledger(**kwargs):
    p = Publication(GEN, **kwargs)
    assert p.publish_init(GEN, 10, "d"*64)
    return p


def test_start_before_finish_and_seek_only_buffered_prefix():
    p = ledger()
    assert p.publish(GEN, fragment())
    assert p.snapshot(GEN)["state"] == "preparing"
    assert not p.seekable(GEN, 0)
    assert p.publish(GEN, fragment(1, 1000, 2000))
    s = p.snapshot(GEN)
    assert s["state"] == "ready"
    assert s["duration_ms"] is None
    assert s["buffered_ms"] == 2000
    assert p.seekable(GEN, 1999)
    assert not p.seekable(GEN, 2000)
    assert not p.seekable(GEN, -1)
    assert p.publish(GEN, fragment(2, 2000, 2500))
    assert s["buffered_ms"] == 2000 and len(s["segments"]) == 2
    assert not p.finish(GEN, 2600)
    assert p.finish(GEN, 2500)
    assert p.snapshot(GEN)["duration_ms"] == 2500
    assert not p.publish(GEN, fragment(3, 2500, 3000))


def test_short_complete_media_can_start_below_buffer_threshold():
    p = ledger()
    assert p.publish(GEN, fragment())
    assert p.finish(GEN, 1000)
    assert p.seekable(GEN, 999)


def test_retransmission_idempotent_conflicts_refused():
    p = ledger()
    f = fragment()
    assert p.publish(GEN, f)
    before = p.snapshot(GEN)
    assert p.publish(GEN, f)
    assert p.publish_init(GEN, 10, "d"*64)
    assert not p.publish(GEN, replace(f, digest="e"*64))
    assert not p.publish_init(GEN, 10, "e"*64)
    assert p.snapshot(GEN) == before


@pytest.mark.parametrize("f", [
    fragment(1), fragment(0, 1), fragment(0, -1), fragment(0, 0, 0),
    fragment(0, 0, 30001), fragment(size=0), fragment(size=True),
    fragment(digest="sampled"), fragment(sequence=True), fragment(end=float("inf")),
    fragment(start=True), fragment(end=1.5),
])
def test_invalid_fragment_does_not_advance_buffer(f):
    p = ledger()
    before = p.snapshot(GEN)
    assert not p.publish(GEN, f)
    assert p.snapshot(GEN) == before


def test_requires_verified_init_and_generation():
    p = Publication(GEN)
    assert not p.publish(GEN, fragment())
    assert not p.publish_init(OTHER, 10, "d"*64)
    assert not p.publish_init(GEN, 10, "wrong")
    assert p.publish_init(GEN, 10, "d"*64)
    assert not p.publish(OTHER, fragment())
    assert p.snapshot(OTHER) is None
    assert not p.finish(OTHER, 1000)
    assert not p.seekable(OTHER, 0)


def test_byte_and_count_limits_account_for_initialization():
    p = ledger(byte_limit=30, segment_limit=2)
    assert p.publish(GEN, fragment())
    assert not p.publish(GEN, fragment(1, 1000, 2000, 11))
    assert p.publish(GEN, fragment(1, 1000, 2000, 10))
    assert p.snapshot(GEN)["bytes"] == 30
    assert not p.publish(GEN, fragment(2, 2000, 3000, 1))


def test_cancel_revokes_all_serving_and_late_publication():
    p = ledger(startup_ms=1)
    assert p.publish(GEN, fragment())
    assert p.seekable(GEN, 0)
    p.cancel()
    assert p.snapshot(GEN) is None
    assert not p.seekable(GEN, 0)
    assert not p.publish_init(GEN, 10, "d"*64)
    assert not p.publish(GEN, fragment())
    assert not p.finish(GEN, 1000)


@pytest.mark.parametrize("kwargs", [
    {"byte_limit": 0}, {"byte_limit": True}, {"segment_limit": 0},
    {"segment_limit": 16385}, {"startup_ms": 30001}, {"startup_ms": 0},
])
def test_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        Publication(GEN, **kwargs)


def test_playlist_lists_only_published_and_ends_only_when_complete():
    p = ledger(startup_ms=1000)
    assert playlist(p.snapshot(GEN), "tok") is None  # preparing
    p.publish(GEN, fragment(0, 0, 1500))
    text = playlist(p.snapshot(GEN), "tok")
    assert "EVENT" in text and "#EXT-X-ENDLIST" not in text
    assert "tok/0.m4s" in text and "tok/1.m4s" not in text
    assert '#EXT-X-MAP:URI="tok/init.mp4"' in text and "#EXT-X-TARGETDURATION:2" in text
    p.finish(GEN, 1500)
    done = playlist(p.snapshot(GEN), "tok")
    assert "VOD" in done and done.rstrip().endswith("#EXT-X-ENDLIST")


def test_playlist_refuses_cancelled_or_unsafe_token():
    p = ledger(startup_ms=1000)
    p.publish(GEN, fragment(0, 0, 1500))
    assert playlist(p.snapshot(GEN), "../x") is None
    assert playlist(p.snapshot(GEN), "") is None
    p.cancel()
    assert playlist(p.snapshot(GEN), "tok") is None
