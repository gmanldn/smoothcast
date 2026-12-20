"""Golden wire fixtures for the mesh record model (MESH2-01, #1228).

These pin the exact canonical bytes the mesh exchanges, so a change to the wire
format, the canonical key order, or the tier projections fails loudly instead of
silently breaking compatibility with an already-deployed peer. They complement
``test_mesh_model.py`` (which checks round-trips and rules) by freezing the
bytes for the current protocol version and for a legacy (older-peer) record.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_model as mm

NODE = "a" * 32
OTHER = "b" * 32
BOOT = "c" * 32

# Captured from encode_record/canonical_json at protocol v1. Any intentional
# wire change must update these vectors together with the version/negotiation.
FULL_WIRE = (
    '{"addresses":["192.168.1.20"],"boot_epoch":1700000000,'
    '"boot_id":"cccccccccccccccccccccccccccccccc","capabilities":["room","screens"],'
    '"clients":[],"edges":[],"incarnation":2,"mesh_port":8801,"name":"Lounge PC",'
    '"node_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","platform":"","protocols":[1],"rev":7,'
    '"room_port":8800,"sources":[],"status":"active","targets":['
    '{"age_ms":0,"formats":[],"id":"uuid-001","kind":"cast","model":"","name":"TV 1",'
    '"owner":"","state":"ready"},'
    '{"age_ms":1200,"formats":["audio/mpeg","video/mp4"],"id":"uuid-002","kind":"cast",'
    '"model":"Chromecast","name":"TV 2","owner":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",'
    '"state":"busy"}],"truncated":false,"v":1,"version":"1.2.0"}'
)
LEGACY_WIRE = (
    '{"addresses":[],"boot_epoch":1,"boot_id":"cccccccccccccccccccccccccccccccc",'
    '"capabilities":["room"],"clients":[],"edges":[],"incarnation":1,"mesh_port":8000,'
    '"name":"Old","node_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","platform":"","protocols":[1],'
    '"rev":1,"room_port":8001,"sources":[],"status":"active","targets":[],"truncated":false,'
    '"v":1,"version":"1.0.0"}'
)
PUBLIC_WIRE = (
    '{"boot_epoch":1700000000,"boot_id":"cccccccccccccccccccccccccccccccc",'
    '"capabilities":["room","screens"],"incarnation":2,"mesh_port":8801,"name":"Lounge PC",'
    '"node_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","protocols":[1],"rev":7,"room_port":8800,'
    '"status":"active","v":1,"version":"1.2.0"}'
)
GUEST_WIRE = (
    '{"boot_epoch":1700000000,"boot_id":"cccccccccccccccccccccccccccccccc",'
    '"capabilities":["room","screens"],"client_count":0,"incarnation":2,"mesh_port":8801,'
    '"name":"Lounge PC","node_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","protocols":[1],"rev":7,'
    '"room_port":8800,"status":"active","targets":['
    '{"age_ms":0,"formats":[],"id":"uuid-001","kind":"cast","model":"","name":"TV 1",'
    '"owner":"","state":"ready"},'
    '{"age_ms":1200,"formats":["audio/mpeg","video/mp4"],"id":"uuid-002","kind":"cast",'
    '"model":"Chromecast","name":"TV 2","owner":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",'
    '"state":"busy"}],"v":1,"version":"1.2.0"}'
)


def _target(index: int = 0, **kw) -> mm.TargetObservation:
    base = dict(id=f"uuid-{index:03d}", kind="cast", name=f"TV {index}")
    base.update(kw)
    return mm.TargetObservation(**base)


def _record(**kw) -> mm.NodeRecord:
    base = dict(node_id=NODE, boot_id=BOOT, name="Lounge PC", version="1.2.0",
                incarnation=2, rev=7, boot_epoch=1_700_000_000,
                capabilities=("room", "screens"), mesh_port=8801, room_port=8800,
                addresses=("192.168.1.20",))
    base.update(kw)
    return mm.NodeRecord(**base)


def _full() -> mm.NodeRecord:
    return _record(
        targets=(_target(2, model="Chromecast", formats=("video/mp4", "audio/mpeg"),
                         state="busy", age_ms=1200, owner=OTHER), _target(1)),
    )


def _legacy() -> mm.NodeRecord:
    """A minimal older-peer record: exactly the fields v1 always carried."""
    return mm.parse_record({
        "v": 1, "node_id": NODE, "boot_id": BOOT, "name": "Old", "version": "1.0.0",
        "incarnation": 1, "rev": 1, "boot_epoch": 1, "capabilities": ["room"],
        "mesh_port": 8000, "room_port": 8001,
    })


@pytest.mark.parametrize("build, golden", [
    (_full, FULL_WIRE),
    (_legacy, LEGACY_WIRE),
])
def test_record_canonical_bytes_are_frozen(build, golden):
    encoded = mm.encode_record(build())
    assert encoded.decode("ascii") == golden
    # Re-encoding a re-parsed record must reproduce the exact same bytes.
    assert mm.encode_record(mm.parse_record_bytes(encoded)) == encoded


def test_legacy_record_is_accepted_and_defaults_are_additive():
    """An older peer's record parses, and the missing fields default without error."""
    rec = _legacy()
    assert rec.protocols == (1,)          # defaulted, not required on the wire
    assert rec.platform == "" and rec.addresses == () and rec.targets == ()
    assert mm.encode_record(rec).decode("ascii") == LEGACY_WIRE


@pytest.mark.parametrize("tier, golden", [
    (mm.public_tier, PUBLIC_WIRE),
    (mm.guest_tier, GUEST_WIRE),
])
def test_tier_projections_are_frozen(tier, golden):
    assert mm.canonical_json(tier(_full())).decode("ascii") == golden


def test_additive_unknown_fields_do_not_change_known_field_bytes():
    """A newer peer's extra top-level fields ride along without disturbing the rest."""
    wire = json.loads(FULL_WIRE)
    wire["future_field"] = "ignored-but-preserved"
    rec = mm.parse_record(wire)
    # Known fields canonicalise identically; the additive field is retained on relay.
    encoded = json.loads(mm.encode_record(rec))
    assert encoded["future_field"] == "ignored-but-preserved"
    for key, value in json.loads(FULL_WIRE).items():
        assert encoded[key] == value


def test_encoded_record_stays_within_the_wire_budget():
    encoded = mm.encode_record(_full())
    assert mm.encoded_size(_full()) == len(encoded) <= mm.MAX_RECORD_BYTES


@pytest.mark.parametrize("bad", [
    "{",                                   # malformed JSON
    '{"v":1,"v":2}',                       # duplicate keys rejected before parsing
    "[]",                                  # wrong top-level type
])
def test_malformed_wire_is_rejected_as_a_model_error(bad):
    with pytest.raises(mm.MeshModelError):
        mm.parse_record_bytes(bad)
