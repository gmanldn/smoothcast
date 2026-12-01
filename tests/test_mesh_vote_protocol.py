import pytest

from mesh_roles import VoteRequest
from mesh_vote_protocol import (
    MAX_BYTES, VoteProtocolError, encode_message, parse_vote_reply,
    parse_vote_request, vote_request_wire,
)

ROOM = "a" * 32
CANDIDATE = "b" * 32
VOTER = "c" * 32
REQUEST = VoteRequest(ROOM, 2, 8, CANDIDATE, 7, 41)


def test_vote_request_has_canonical_versioned_wire_form():
    wire = vote_request_wire(REQUEST)
    assert wire == {
        "schema": 1, "kind": "vote_request", "room_id": ROOM,
        "config_epoch": 2, "term": 8, "candidate": CANDIDATE,
        "last_log_term": 7, "last_log_index": 41,
    }
    assert parse_vote_request(wire, authenticated_sender=CANDIDATE) == REQUEST


def test_vote_reply_is_bound_to_authenticated_voter_and_exact_request():
    wire = {
        "schema": 1, "kind": "vote_reply", "room_id": ROOM,
        "config_epoch": 2, "term": 8, "candidate": CANDIDATE,
        "voter": VOTER, "granted": True,
    }
    reply = parse_vote_reply(wire, authenticated_sender=VOTER, request=REQUEST)
    assert reply.granted
    with pytest.raises(VoteProtocolError, match="voter_sender_mismatch"):
        parse_vote_reply(wire, authenticated_sender=CANDIDATE, request=REQUEST)
    with pytest.raises(VoteProtocolError, match="reply_request_mismatch"):
        parse_vote_reply(wire, authenticated_sender=VOTER,
                         request=VoteRequest(ROOM, 2, 9, CANDIDATE, 7, 41))


@pytest.mark.parametrize("changes,code", [
    ({"schema": 2}, "unsupported_schema"),
    ({"schema": True}, "unsupported_schema"),
    ({"kind": "vote_reply"}, "wrong_kind"),
    ({"config_epoch": True}, "invalid_config_epoch"),
    ({"term": 0}, "invalid_term"),
    ({"term": 2**53}, "invalid_term"),
    ({"term": 1}, "invalid_log_term"),          # log entry term cannot exceed the term
    ({"candidate": "not-an-id"}, "invalid_candidate"),
])
def test_vote_request_rejects_bad_required_fields(changes, code):
    wire = vote_request_wire(REQUEST) | changes
    with pytest.raises(VoteProtocolError, match=code):
        parse_vote_request(wire, authenticated_sender=CANDIDATE)


def test_optional_fields_are_ignored_and_encoding_is_bounded():
    wire = vote_request_wire(REQUEST) | {"future_optional": {"hint": "x"}}
    assert parse_vote_request(wire, authenticated_sender=CANDIDATE) == REQUEST
    assert len(encode_message(wire)) < MAX_BYTES
    with pytest.raises(VoteProtocolError, match="message_too_large"):
        encode_message({"payload": "x" * MAX_BYTES})


def test_reply_requires_real_boolean_and_explicit_decision():
    wire = {
        "schema": 1, "kind": "vote_reply", "room_id": ROOM,
        "config_epoch": 2, "term": 8, "candidate": CANDIDATE,
        "voter": VOTER, "granted": 1,
    }
    with pytest.raises(VoteProtocolError, match="invalid_granted"):
        parse_vote_reply(wire, authenticated_sender=VOTER, request=REQUEST)
    del wire["granted"]
    with pytest.raises(VoteProtocolError, match="missing_field"):
        parse_vote_reply(wire, authenticated_sender=VOTER, request=REQUEST)


@pytest.mark.parametrize("field,bad", [
    ("term", True), ("term", 1.0), ("term", 0), ("term", 2**53),
    ("config_epoch", True), ("config_epoch", 1.0),
    ("config_epoch", 0), ("config_epoch", 2**53),
])
def test_reply_requires_integer_counters_even_when_numerically_equal(field, bad):
    request = VoteRequest(ROOM, 1, 1, CANDIDATE, 0, 0)
    wire = {
        "schema": 1, "kind": "vote_reply", "room_id": ROOM,
        "config_epoch": 1, "term": 1, "candidate": CANDIDATE,
        "voter": VOTER, "granted": True,
    }
    wire[field] = bad
    with pytest.raises(VoteProtocolError, match="invalid_" + field):
        parse_vote_reply(wire, authenticated_sender=VOTER, request=request)


def test_vote_extension_preflight_rejects_large_or_deep_objects(monkeypatch):
    import mesh_vote_protocol as protocol

    deep = []
    for _ in range(40):
        deep = [deep]

    def should_not_serialize(*args, **kwargs):
        pytest.fail("oversized extension reached serialization")

    monkeypatch.setattr(protocol.json, "dumps", should_not_serialize)
    for extension in (["x"] * MAX_BYTES, {"large": "x" * MAX_BYTES},
                      deep, {1: "non-string key"}, 1 << (MAX_BYTES * 4)):
        with pytest.raises(VoteProtocolError):
            parse_vote_request(vote_request_wire(REQUEST) | {"future": extension},
                               authenticated_sender=CANDIDATE)


def test_encode_serializes_only_once(monkeypatch):
    import mesh_vote_protocol as protocol

    original = protocol.json.dumps
    calls = []

    def count(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(protocol.json, "dumps", count)
    assert encode_message(vote_request_wire(REQUEST))
    assert len(calls) == 1


def test_aggregate_numeric_extension_is_rejected_before_encoding(monkeypatch):
    import mesh_vote_protocol as protocol

    def forbidden(*args, **kwargs):
        pytest.fail("oversized integer aggregate reached JSON encoding")

    monkeypatch.setattr(protocol.json, "dumps", forbidden)
    for sign in (-1, 1):
        # Each individual integer is within the wire byte limit, but their
        # aggregate decimal representation is far larger.
        extension = [sign * (1 << 8000)] * 3
        with pytest.raises(VoteProtocolError, match="message_too_large"):
            parse_vote_request(vote_request_wire(REQUEST) | {"future": extension},
                               authenticated_sender=CANDIDATE)


def test_bounded_numeric_optional_extension_is_preserved_on_encoding():
    import json

    wire = vote_request_wire(REQUEST) | {"future": [-1, 0, 1, 1 << 100]}
    assert json.loads(encode_message(wire)) == wire
    assert parse_vote_request(wire, authenticated_sender=CANDIDATE) == REQUEST
