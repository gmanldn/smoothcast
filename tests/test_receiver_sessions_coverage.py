"""Isolation, caps and stale-token behaviour of the receiver session registry (#132)."""
from __future__ import annotations

import pytest

from receiver_sessions import MAX_SESSIONS, STATES, Sessions


def test_cap_blocks_new_receivers_but_allows_replacing_existing():
    s = Sessions(max_sessions=2)
    a = s.start("a", "m1")
    s.start("b", "m2")
    assert s.start("c", "m3") is None
    again = s.start("a", "m4")
    assert again and again.token != a.token and s.get("a").media == "m4"
    assert len(s.active()) == 2


def test_default_cap_constant():
    s = Sessions()
    for i in range(MAX_SESSIONS):
        assert s.start(f"r{i}", "m")
    assert s.start("extra", "m") is None


def test_replaced_session_token_is_dead_everywhere():
    s = Sessions()
    old = s.start("a", "m")
    s.start("a", "m2")
    assert s.resolve(old.token) is None
    assert not s.update("a", old.token, state="playing")
    assert not s.stop("a", old.token)
    assert s.get("a").state == "starting"


@pytest.mark.parametrize("state", ["bogus", "", "PLAYING"])
def test_update_rejects_unknown_state_without_mutation(state):
    s = Sessions()
    t = s.start("a", "m")
    assert not s.update("a", t.token, state=state, position=99)
    assert s.get("a").position == 0.0


def test_update_only_applies_whitelisted_fields():
    s = Sessions()
    t = s.start("a", "m")
    assert s.update("a", t.token, state="playing", position=12.5, media="evil", extra="x")
    got = s.get("a")
    assert (got.state, got.position, got.media, got.token, got.receiver) == ("playing", 12.5, "m", t.token, "a")
    assert not hasattr(got, "extra")
    assert s.update("a", t.token)  # empty update is a valid no-op


def test_update_on_unknown_receiver_or_non_string_token():
    s = Sessions()
    t = s.start("a", "m")
    assert not s.update("zzz", t.token, state="paused")
    assert not s.update("a", None, state="paused")  # str(None) cannot match
    assert not s.update("a", 123, state="paused")


def test_fail_truncates_and_stringifies_error():
    s = Sessions()
    t = s.start("a", "m")
    assert s.fail("a", t.token, "x" * 500)
    got = s.get("a")
    assert got.state == "error" and len(got.error) == 200
    assert s.fail("a", t.token, ValueError("boom")) and s.get("a").error == "boom"
    assert not s.fail("a", "wrong", "nope") and s.get("a").error == "boom"


def test_stop_semantics_and_isolation():
    s = Sessions()
    s.start("a", "m")
    b = s.start("b", "m")
    assert not s.stop("a", b.token)         # another receiver's token cannot stop a
    assert not s.stop("nope")
    assert s.stop("a")                      # token optional
    assert s.get("a") is None and s.get("b") is b
    assert s.stop("b", b.token) and s.active() == []


def test_resolve_finds_owner_and_rejects_garbage():
    s = Sessions()
    a = s.start("a", "m")
    b = s.start("b", "m")
    assert s.resolve(b.token) is b and s.resolve(a.token) is a
    assert s.resolve("") is None and s.resolve(None) is None


def test_tokens_unique_and_states_tuple_stable():
    s = Sessions()
    tokens = {s.start(f"r{i}", "m").token for i in range(MAX_SESSIONS)}
    assert len(tokens) == MAX_SESSIONS
    assert "error" in STATES and "starting" in STATES
