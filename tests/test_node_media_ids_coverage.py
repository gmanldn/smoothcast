"""Scoped, expiring media-id validation edge cases (#355)."""
from __future__ import annotations

import math

import pytest

from node_media_ids import DEFAULT_TTL_S, SharedMedia


@pytest.fixture
def sm():
    s = SharedMedia(b"k" * 32)
    s.share("film", "/host/film.mkv")
    return s


def test_issue_and_resolve_roundtrip_with_ttl_clamps(sm):
    mid = sm.issue("film", "peer", 1000)
    assert mid.startswith("film.") and sm.resolve(mid, "peer", 1000) == ("/host/film.mkv", "")
    assert mid.split(".")[1] == str(1000 + int(DEFAULT_TTL_S))
    assert sm.issue("film", "peer", 0, ttl=0.0).split(".")[1] == "1"            # min 1s
    assert sm.issue("film", "peer", 0, ttl=10 ** 9).split(".")[1] == str(24 * 3600)  # max 24h


def test_expiry_boundary_is_exclusive(sm):
    mid = sm.issue("film", "peer", 0, ttl=60)
    assert sm.resolve(mid, "peer", 59.9)[0] is not None
    assert sm.resolve(mid, "peer", 60) == (None, "Link expired. Ask again.")


@pytest.mark.parametrize("kwargs", [
    dict(item_key="nope", peer="p", now=0), dict(item_key="film", peer="", now=0),
    dict(item_key="film", peer="p" * 257, now=0), dict(item_key="f" * 257, peer="p", now=0),
    dict(item_key=5, peer="p", now=0), dict(item_key="film", peer=None, now=0),
    dict(item_key="film", peer="p", now="0"), dict(item_key="film", peer="p", now=math.nan),
    dict(item_key="film", peer="p", now=math.inf), dict(item_key="film", peer="p", now=0, ttl=math.nan),
    dict(item_key="film", peer="p", now=0, ttl="5"), dict(item_key="film", peer="p", now=None),
])
def test_issue_rejects_bad_input(sm, kwargs):
    assert sm.issue(**kwargs) is None


def test_id_is_bound_to_one_peer(sm):
    mid = sm.issue("film", "alice", 0)
    assert sm.resolve(mid, "bob", 1) == (None, "Invalid media id.")


@pytest.mark.parametrize("media_id", [
    "", "film", "film.123", "film.abc.0123456789abcdef01234567", "film.1." + "g" * 24,
    "film.1." + "A" * 24, "film.1.short", "film.1." + "0" * 25, "x" * 600,
])
def test_resolve_rejects_malformed_ids(sm, media_id):
    assert sm.resolve(media_id, "p", 0) == (None, "Invalid media id.")


@pytest.mark.parametrize("args", [(None, "p", 0), (5, "p", 0), ("a.1." + "0" * 24, "", 0),
                                  ("a.1." + "0" * 24, None, 0), ("a.1." + "0" * 24, "p" * 257, 0),
                                  ("a.1." + "0" * 24, "p", "0"), ("a.1." + "0" * 24, "p", math.inf)])
def test_resolve_rejects_bad_types(sm, args):
    assert sm.resolve(*args) == (None, "Invalid media id.")


def test_tampered_expiry_or_signature_rejected(sm):
    key, exp, sig = sm.issue("film", "p", 0, ttl=60).rsplit(".", 2)
    assert sm.resolve(f"{key}.{int(exp) + 1000}.{sig}", "p", 1) == (None, "Invalid media id.")
    flipped = ("0" if sig[0] != "0" else "1") + sig[1:]
    assert sm.resolve(f"{key}.{exp}.{flipped}", "p", 1) == (None, "Invalid media id.")


def test_unshare_revoke_and_reshare_generations(sm):
    mid = sm.issue("film", "p", 0)
    sm.revoke_peer("p")
    assert sm.resolve(mid, "p", 1) == (None, "Device was revoked.")
    assert sm.issue("film", "p", 0) is None
    other = sm.issue("film", "q", 0)
    sm.unshare("film")
    assert sm.resolve(other, "q", 1) == (None, "That item is no longer shared.")
    sm.unshare("film")  # idempotent
    sm.share("film", "/host/film.mkv")
    assert sm.resolve(other, "q", 1) == (None, "Invalid media id.")  # new generation kills old ids


def test_resharing_same_ref_keeps_existing_ids_valid_but_new_ref_rotates(sm):
    mid = sm.issue("film", "p", 0)
    sm.share("film", "/host/film.mkv")
    assert sm.resolve(mid, "p", 1)[0] == "/host/film.mkv"
    sm.share("film", "/host/other.mkv")
    assert sm.resolve(mid, "p", 1) == (None, "Invalid media id.")


def test_different_secrets_do_not_cross_validate():
    a, b = SharedMedia(b"a" * 32), SharedMedia(b"b" * 32)
    a.share("x", "/a")
    b.share("x", "/a")
    a_id = a.issue("x", "p", 0)
    assert b.resolve(a_id, "p", 1) == (None, "Invalid media id.")


def test_item_key_containing_dots_roundtrips():
    s = SharedMedia(b"z" * 32)
    s.share("a.b.c", "/ref")
    assert s.resolve(s.issue("a.b.c", "p", 0), "p", 1) == ("/ref", "")
