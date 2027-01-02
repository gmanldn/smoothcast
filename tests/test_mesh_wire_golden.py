"""Golden frames for every mesh message and the version rules (#9320).

``tests/test_mesh_wire_fixtures.py`` freezes record canonicalisation and tier
projections; this file freezes one example of each message on the wire and
proves today's handlers still accept it.
"""
from __future__ import annotations

from dataclasses import is_dataclass, replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parents[0] / "src"), str(TESTS), str(TESTS / "fixtures" / "mesh_wire")]
import mesh_acquisition_activity as activity
import mesh_acquisition_bridge as job_bridge
import mesh_acquisition_rpc as job_wire
import mesh_beacon as beacon
import mesh_membership as membership
import mesh_metadata_bridge as metadata_bridge
import mesh_model as mm
import mesh_rpc
import mesh_share_bridge as share_bridge
import mesh_share_rpc as share_wire
import mesh_sim as ms
import peer_protocol as pp
import regen
from mesh_full_node import FullNode

V1 = TESTS / "fixtures" / "mesh_wire" / "v1"
RULE = ("Mesh wire change rule (docs/MESH_PROTOCOL.md): within a protocol version fields may be "
        "added, never repurposed or removed; a breaking change adds a version and keeps decoding "
        "the previous one for at least one minor release.")


def frame(name: str) -> bytes:
    return (V1 / f"{name}.wire").read_bytes()


def body_of(name: str) -> dict:
    data = frame(name)
    if name.endswith(".request"):
        data = data.partition(b"\n")[2]
    return mesh_rpc._decode_object(data)


# -- golden bytes --------------------------------------------------------------

def test_the_fixture_set_is_complete_and_matches_what_is_sent_today():
    expected = regen.frames()
    assert {p.name for p in V1.glob("*.wire")} == set(expected), RULE
    changed = [name for name, data in expected.items() if (V1 / name).read_bytes() != data]
    assert not changed, f"{changed} changed. {RULE}"


@pytest.mark.parametrize("name", sorted(regen.beacons()))
def test_beacon_frames_decode_to_the_same_values_and_re_encode_identically(name):
    message = beacon.decode(frame(f"beacon-{name}"))
    assert message == regen.beacons()[name], RULE
    assert beacon.encode(message) == frame(f"beacon-{name}"), RULE


def test_the_record_frame_decodes_to_the_same_values_and_re_encodes_identically():
    record = mm.parse_record_bytes(frame("record"))
    assert record == regen.record(), RULE
    assert mm.encode_record(record) == frame("record"), RULE


@pytest.mark.parametrize("path", sorted(V1.glob("rpc-*.wire")) + sorted(V1.glob("job-*.wire"))
                         + sorted(V1.glob("share-*.wire")), ids=lambda p: p.stem)
def test_rpc_frames_re_encode_identically(path):
    name, data = path.stem, path.read_bytes()
    if name.endswith(".request"):
        kind = data.partition(b"\n")[0].decode("ascii")
        assert mesh_rpc.encode_request(kind, body_of(name)) == data, RULE
    else:
        assert mesh_rpc._encode_object(body_of(name)) == data, RULE


def test_job_and_share_messages_pass_todays_validators():
    for name in job_wire._FIELDS:
        message = body_of(f"job-{name}")
        assert job_wire.parse(message) == regen.job_messages()[name], RULE
    for name in regen.share_messages():
        assert share_wire.parse(body_of(f"share-{name}")) == regen.share_messages()[name], RULE


# -- every type has a fixture ---------------------------------------------------

def test_every_mesh_model_wire_type_is_in_the_record_fixture():
    types = {cls for cls in vars(mm).values()
             if isinstance(cls, type) and is_dataclass(cls) and hasattr(cls, "to_wire")}
    record = mm.parse_record_bytes(frame("record"))
    present = {type(record)} | {type(item) for items in (record.targets, record.clients,
                                                         record.sources, record.edges)
                                for item in items}
    assert types == present, f"a mesh_model wire type has no fixture. {RULE}"


def test_every_beacon_and_message_kind_has_a_fixture():
    assert set(beacon._KINDS.values()) == set(regen.beacons())
    assert set(job_wire._FIELDS) | job_bridge._SEARCH_TYPES == set(regen.job_messages())


def test_every_registered_rpc_kind_has_a_fixture(monkeypatch):
    registered = set()
    original = mesh_rpc.RpcRouter.register

    def spy(self, kind, handler, **kwargs):
        registered.add(kind)
        original(self, kind, handler, **kwargs)

    monkeypatch.setattr(mesh_rpc.RpcRouter, "register", spy)
    ms.SimWorld(1, FullNode).join(2)
    registered |= {activity.RPC_KIND, job_bridge.RPC_KIND, share_bridge.RPC_KIND,
                   metadata_bridge.RPC_KIND}
    fixtures = {path.read_bytes().partition(b"\n")[0].decode("ascii")
                for path in V1.glob("rpc-*.request.wire")}
    assert registered == fixtures, RULE


# -- today's handlers accept the frames and answer in the frozen shape -----------

def settled():
    world = ms.SimWorld(1, FullNode)
    world.join(3)
    world.assert_converged(5000)
    world.run(3)
    return world


def test_membership_and_sync_handlers_accept_the_frames():
    node = settled().running()[0].node
    member = node.membership
    assert set(member._on_ping("192.168.1.9", body_of("rpc-ping.request"))) == set(
        body_of("rpc-ping.reply")), RULE
    assert set(member._on_pingreq("192.168.1.9", body_of("rpc-pingreq.request"))) == set(
        body_of("rpc-pingreq.reply")), RULE
    reply = node.replicator._on_sync("192.168.1.9", body_of("rpc-sync.request"))
    assert set(reply) == set(body_of("rpc-sync-diff.reply")), RULE
    same = {**body_of("rpc-sync.request"), "hash": node.state.digest_hash()}
    assert set(node.replicator._on_sync("192.168.1.9", same)) == set(
        body_of("rpc-sync-same.reply")), RULE
    push = node.replicator._on_push("192.168.1.9", body_of("rpc-push.request"))
    assert set(push) == set(body_of("rpc-push.reply")), RULE


def bridge_args():
    """A receiver that is the fixtures' target and already holds their sender as alive."""
    peer = SimpleNamespace(node_id=regen.PEER, boot_id=regen.PEER_BOOT,
                           address="192.168.1.30", status=membership.ALIVE)
    return dict(
        clock=SimpleNamespace(monotonic=lambda: 0.0),
        rpc=SimpleNamespace(register=lambda *a, **k: None), members=lambda: [peer],
        record=lambda _node: None,
        own=lambda: SimpleNamespace(node_id=regen.NODE, boot_id=regen.BOOT), version="1.2.0")


def answers(name):
    args = bridge_args()
    if name == "acquisition-status":
        jobs = body_of("rpc-acquisition-status.reply")["jobs"]
        return activity.AcquisitionActivity(local_jobs=lambda: jobs, **args)
    worker = SimpleNamespace(handle=lambda *a, **k: body_of(f"rpc-{name}.reply")["reply"])
    if name == "acquisition-job":
        return job_bridge.AcquisitionBridge(call_soon=lambda f: f(), worker=worker,
                                            accept=lambda: True, **args)
    return share_bridge.ShareBridge(call_soon=lambda f: f(), worker=worker, **args)


@pytest.mark.parametrize("name", ["acquisition-status", "acquisition-job", "share-transfer"])
def test_bridge_handlers_accept_the_frames_and_ignore_an_added_envelope_field(name):
    bridge = answers(name)
    for body in (body_of(f"rpc-{name}.request"),
                 {**body_of(f"rpc-{name}.request"), "future_field": 1}):
        reply = bridge._answer("192.168.1.30", body)
        assert reply is not None and set(reply) == set(body_of(f"rpc-{name}.reply")), RULE


def test_the_public_metadata_frames_are_accepted_and_answered_in_the_frozen_shape():
    bridge = metadata_bridge.MetadataBridge(
        call_soon=lambda f: f(), cache=lambda: None, consent=lambda: False, **bridge_args())
    offers = body_of("rpc-public-metadata.reply")["reply"]["offers"]
    bridge._work = lambda _fn, done: done(offers)
    request = body_of("rpc-public-metadata.request")
    first = bridge._answer("192.168.1.30", request)
    assert first["reply"] == {"state": "pending"}, RULE
    assert bridge._answer("192.168.1.30", request) == body_of("rpc-public-metadata.reply"), RULE
    want = metadata_bridge.parse_want(request["msg"])
    assert metadata_bridge.read_offers({"offers": offers}, want) == {
        "apple:movie:123": offers[0][1].encode("utf-8")}, RULE


# -- rules ----------------------------------------------------------------------

def with_field(data: bytes, **extra) -> bytes:
    return json.dumps({**json.loads(data), **extra}).encode("ascii")


@pytest.mark.parametrize("name", sorted(regen.beacons()))
def test_an_unknown_beacon_field_is_ignored(name):
    assert beacon.decode(with_field(frame(f"beacon-{name}"), zz=1)) == regen.beacons()[name]


def test_an_unknown_record_or_handshake_field_leaves_known_values_alone():
    record = mm.parse_record_bytes(with_field(frame("record"), future_field="x"))
    assert replace(record, extra=()) == regen.record()
    node = settled().running()[0].node
    body = body_of("rpc-push.request")
    body["hello"]["future_field"] = body["future_field"] = 1
    assert "refused" not in node.replicator._on_push("192.168.1.9", body)


def test_control_messages_stay_closed_schema():
    """Documented exception: these act on files, so a new field needs a new capability."""
    with pytest.raises(job_wire.WireError):
        job_wire.parse({**body_of("job-offer"), "future_field": 1})
    with pytest.raises(share_wire.ShareWireError):
        share_wire.parse({**body_of("share-ticket"), "future_field": 1})


def test_a_newer_record_is_refused_with_the_named_error():
    with pytest.raises(mm.UnsupportedProtocolError):
        mm.parse_record_bytes(with_field(frame("record"), v=mm.PROTOCOL_VERSION + 1))


def test_a_newer_peer_is_refused_without_losing_its_membership():
    world = settled()
    here, there = world.running()[:2]
    node = here.node
    newer = with_field(beacon.encode(beacon.Message(
        "heartbeat", there.node_id, there.boot_id, 0, 1, 1, 8801, "0" * 16)),
        v=beacon.PROTOCOL_VERSION + 1)
    with pytest.raises(mm.UnsupportedProtocolError):
        beacon.decode(newer)
    malformed, events = node.beacon.stats.malformed, len(node.membership_events)
    node.beacon._on_datagram(SimpleNamespace(src=there.address, port=8801, payload=newer))
    record = json.loads(with_field(frame("record"), v=mm.PROTOCOL_VERSION + 1,
                                   node_id=there.node_id, boot_id=there.boot_id))
    node.replicator._on_push(there.address, {**body_of("rpc-push.request"), "records": [record]})
    assert node.beacon.stats.malformed == malformed + 1
    assert len(node.membership_events) == events
    assert node.membership.member(there.node_id).status == membership.ALIVE


def test_membership_and_sync_frames_have_the_fields_the_mesh_really_sends(monkeypatch):
    """Ties the hand-written ping/sync/push frames to what running nodes encode."""
    requests, replies = {}, set()
    original = mesh_rpc._encode_object

    def spy(body, *, prefix=b""):
        if prefix:
            requests.setdefault(prefix.strip().decode("ascii"), set()).update(body)
        else:
            replies.add(frozenset(body))
        return original(body, prefix=prefix)

    monkeypatch.setattr(mesh_rpc, "_encode_object", spy)
    world = settled()
    world.add_target(world.running()[0], "tv-1")
    world.run(10)
    world.crash(world.running()[1])
    world.run(20)
    assert set(requests) == {"ping", "pingreq", "sync", "push"}
    for kind, keys in requests.items():
        assert keys == set(body_of(f"rpc-{kind}.request")), f"{kind}: {RULE}"
    for name in ("pingreq", "sync-same", "sync-diff", "push"):
        assert frozenset(body_of(f"rpc-{name}.reply")) in replies, f"{name}: {RULE}"


def test_a_newer_peer_that_still_speaks_this_protocol_is_accepted():
    newer = pp.parse_handshake({"proto": pp.PROTOCOL + 1, "min_proto": pp.PROTOCOL,
                                "app_version": "9.0.0", "caps": ["mesh.records.v1"]})
    assert pp.negotiate(pp.local_handshake("1.2.0"), newer).proto == pp.PROTOCOL
