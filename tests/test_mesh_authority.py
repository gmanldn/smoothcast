"""Headless Mesh 2.0 contract regressions; no authority is activated."""
from dataclasses import replace

import pytest

from mesh_authority import (
    CAPABILITY, MAX_BYTES, MAX_COUNTER, AuthorityError, Fence,
    check_admission, parse_command, parse_receipt,
)
from peer_protocol import legacy_handshake, local_handshake, negotiate

ROOM = "a" * 32
SENDER = "b" * 32
SESSION = "c" * 32
LOCAL = local_handshake("2.3.625", (CAPABILITY,))
AGREEMENT = negotiate(LOCAL, LOCAL)


def wire(**changes):
    return dict(v=1, room_id=ROOM, sender_id=SENDER, command_id="op-1",
                term=3, config_epoch=2, expected_revision=7,
                target_id="cast:tv", session_id=SESSION, generation=4,
                action="cast_now", payload={"media_id": "film-1"}, **{}) | changes


FENCE = Fence(ROOM, 3, 2, 7, "cast:tv", SESSION, 4)


def admit(command, fence=FENCE, **changes):
    return check_admission(command, fence, **(
        {"agreement": AGREEMENT, "authenticated_sender": SENDER} | changes))


def test_canonical_wire_and_mutation_isolation():
    raw = wire(future={"flag": True})
    command = parse_command(raw)
    reordered = dict(reversed(list(raw.items())))
    assert parse_command(reordered).fingerprint == command.fingerprint
    assert command.wire() == raw
    raw["payload"]["media_id"] = "other"
    assert command.wire()["payload"]["media_id"] == "film-1"
    assert admit(command) == "new"


@pytest.mark.parametrize("changes", [
    {"v": True}, {"v": 2}, {"term": True}, {"term": 0},
    {"config_epoch": False}, {"expected_revision": MAX_COUNTER + 1},
    {"generation": -1}, {"sender_id": "bad"}, {"room_id": ""},
    {"session_id": "A" * 32}, {"command_id": "a" * 129},
    {"target_id": ""}, {"action": []}, {"payload": None},
    {"payload": {"bad": float("nan")}}, {"payload": {1: "bad"}},
    {"payload": {"big": "x" * MAX_BYTES}},
    {"payload": {"many": list(range(300))}},
    {"payload": {"deep": [[[[[[[0]]]]]]]}},
])
def test_malformed_or_oversized_rejected(changes):
    with pytest.raises(AuthorityError):
        parse_command(wire(**changes))


@pytest.mark.parametrize("changes,code", [
    ({"room_id": "d" * 32}, "wrong_room"),
    ({"term": 2}, "stale_authority"),
    ({"config_epoch": 1}, "stale_authority"),
    ({"revision": 8}, "stale_revision"),
    ({"target_id": "cast:other"}, "stale_target"),
    ({"session_id": "d" * 32}, "stale_target"),
    ({"generation": 5}, "stale_target"),
])
def test_current_fence_required(changes, code):
    with pytest.raises(AuthorityError, match=code):
        admit(parse_command(wire()), replace(FENCE, **changes))


def test_sender_identity_and_negotiated_capability_required():
    command = parse_command(wire())
    with pytest.raises(AuthorityError, match="wrong_sender"):
        admit(command, authenticated_sender="d" * 32)
    for agreement in (None, negotiate(LOCAL, legacy_handshake(), legacy=True),
                      negotiate(LOCAL, LOCAL, disabled=frozenset({CAPABILITY}))):
        with pytest.raises(AuthorityError, match="capability_required"):
            admit(command, agreement=agreement)


def test_replay_is_receipt_only_even_after_term_changes():
    command = parse_command(wire())
    newer = replace(FENCE, term=4, revision=8, generation=5)
    assert admit(command, newer, prior_fingerprint=command.fingerprint) == "replay"
    for altered in (wire(payload={"media_id": "other"}), wire(future=1)):
        with pytest.raises(AuthorityError, match="altered_replay"):
            admit(parse_command(altered), newer, prior_fingerprint=command.fingerprint)
    with pytest.raises(AuthorityError, match="wrong_sender"):
        admit(command, prior_fingerprint=command.fingerprint,
              authenticated_sender="d" * 32)


@pytest.mark.parametrize("phase,index", [
    ("pending", None), ("admitted", None), ("committed", 8), ("dispatched", 8),
    ("confirmed", 8), ("rejected", None), ("rejected", 8), ("failed", 8),
    ("uncertain", 8), ("superseded", None), ("superseded", 8),
])
def test_receipt_phases(phase, index):
    raw = dict(v=1, command_id="op-1", term=3, config_epoch=2,
               phase=phase, commit_index=index, reason="ok", future=True)
    receipt = parse_receipt(raw)
    assert (receipt.phase, receipt.commit_index) == (phase, index)


@pytest.mark.parametrize("phase,index", [
    ("pending", 8), ("admitted", 8), ("failed", None),
    ("committed", None), ("dispatched", None),
    ("confirmed", None), ("uncertain", None), ("confirmed", True),
    ("committed", 0), ("unknown", 1),
])
def test_receipt_cannot_claim_impossible_phase(phase, index):
    with pytest.raises(AuthorityError):
        parse_receipt(dict(v=1, command_id="op-1", term=3, config_epoch=2,
                           phase=phase, commit_index=index, reason="ok"))


def test_receipt_requires_explicit_nullable_commit_index():
    with pytest.raises(AuthorityError, match="missing_commit_index"):
        parse_receipt(dict(v=1, command_id="op-1", term=3, config_epoch=2,
                           phase="pending", reason="ok"))


def test_receipt_canonical_wire_retains_detached_additive_fields():
    raw = dict(v=1, command_id="op-1", term=3, config_epoch=2,
               phase="confirmed", commit_index=8, reason="ok", future={"flag": True})
    receipt = parse_receipt(raw)
    assert receipt.canonical == (
        '{"command_id":"op-1","commit_index":8,"config_epoch":2,'
        '"future":{"flag":true},"phase":"confirmed","reason":"ok","term":3,"v":1}'
    )
    assert parse_receipt(receipt.wire()) == receipt
    receipt.wire()["future"]["flag"] = False
    raw["future"]["flag"] = False
    assert receipt.wire()["future"] == {"flag": True}
