"""Focused boundary regression for mesh counter validation (#16).

The fix rejects out-of-range incarnation/revision counters on decode and on
outbound encode, and it stops a suspicion or an acknowledgement from moving
local or peer state to a counter that can no longer be incremented inside the
protocol range. No GUI and no real receiver are involved.
"""
from __future__ import annotations

import json
import random
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_beacon as mb
import mesh_membership as mem
import mesh_model as mm

MAX = mm._MAX_COUNTER
NODE, BOOT, PEER, PEER_BOOT = "a" * 32, "b" * 32, "c" * 32, "d" * 32


def message(**kw):
    base = dict(kind="heartbeat", node_id=NODE, boot_id=BOOT, incarnation=1,
                rev=1, boot_epoch=1_700_000_000, port=8801, nonce="0123456789abcdef")
    base.update(kw)
    return mb.Message(**base)


# -- outbound encode enforces the protocol bound the decoder already applies --

@pytest.mark.parametrize("incarnation", [0, MAX])
def test_encode_accepts_in_range_incarnations(incarnation):
    assert mb.decode(mb.encode(message(incarnation=incarnation))).incarnation == incarnation


@pytest.mark.parametrize("field,bad", [("incarnation", -1), ("incarnation", MAX + 1),
                                       ("rev", -1), ("rev", MAX + 1),
                                       ("boot_epoch", -1), ("boot_epoch", MAX + 1)])
def test_encode_rejects_out_of_range_counters(field, bad):
    with pytest.raises(mb.BeaconError):
        mb.encode(message(**{field: bad}))


def test_encode_bounds_boot_epoch_like_the_decoder():
    # A boot epoch above the decoder's bound must not encode as a valid beacon:
    # peers would reject it, so the encoder enforces the same protocol maximum.
    with pytest.raises(mb.BeaconError):
        mb.encode(message(boot_epoch=mm._MAX_EPOCH + 1))
    assert mb.decode(mb.encode(message(boot_epoch=mm._MAX_EPOCH))).boot_epoch == mm._MAX_EPOCH


@pytest.mark.parametrize("field,bad", [("i", -1), ("i", MAX + 1),
                                       ("r", MAX + 1), ("e", mm._MAX_EPOCH + 1)])
def test_decode_rejects_out_of_range_counters(field, bad):
    raw = json.loads(mb.encode(message()).decode())
    raw[field] = bad
    with pytest.raises(mb.BeaconError):
        mb.decode(json.dumps(raw).encode())


# -- membership: suspicion / refutation cannot leave the counter range --------

class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        self.now += 0.5
        return self.now

    def wall(self):
        return self.now


class FakeBeacon:
    def __init__(self, local):
        self.local = local
        self.announced = []

    def update_local(self, *, rev=None, incarnation=None):
        if rev is not None:
            self.local.rev = rev
        if incarnation is not None:
            self.local.incarnation = incarnation
        self.announced.append(incarnation)


class FakeRpc:
    def __init__(self):
        self.handlers = {}
        self.reply = None

    def register(self, name, handler):
        self.handlers[name] = handler

    def call(self, endpoint, method, body, reply, timeout):
        self.reply = reply


def membership(incarnation=2):
    local = mb.LocalState(NODE, BOOT, 1_700_000_000, 8801, incarnation=incarnation, rev=1)
    beacon = FakeBeacon(local)
    rpc = FakeRpc()
    events = []
    m = mem.Membership(clock=FakeClock(), rpc=rpc, rng=random.Random(0),
                       beacon=beacon, on_event=events.append)
    return m, beacon, rpc, events


def seed_member(m, incarnation=5):
    m.on_beacon_event(mb.PeerSeen(node_id=PEER, boot_id=PEER_BOOT, address="192.168.1.5",
                                  port=8801, incarnation=incarnation, rev=1,
                                  boot_epoch=1_700_000_000, why="new"))
    return m.member(PEER)


def test_local_suspect_within_range_refutes_by_raising_incarnation():
    m, beacon, rpc, _ = membership(incarnation=2)
    reply = m._on_ping("192.168.1.9", {"suspect": 2})
    assert reply["incarnation"] == 3 and beacon.local.incarnation == 3
    assert beacon.announced == [3]
    assert m._on_ping("192.168.1.9", {"suspect": 2})["incarnation"] == 3
    assert beacon.announced == [3]


@pytest.mark.parametrize("forged", [3, 5, MAX - 1])
def test_unannounced_higher_suspect_never_inflates_incarnation(forged):
    m, beacon, _rpc, _ = membership(incarnation=2)
    for _ in range(2):
        assert m._on_ping("192.168.1.9", {"suspect": forged})["incarnation"] == 2
        assert beacon.local.incarnation == 2 and beacon.announced == []


def test_local_counter_at_ceiling_cannot_overflow():
    m, beacon, _rpc, _ = membership(incarnation=MAX)
    assert m._on_ping("192.168.1.9", {"suspect": MAX})["incarnation"] == MAX
    assert beacon.local.incarnation == MAX and beacon.announced == []


@pytest.mark.parametrize("bad", [MAX, MAX + 1, -1, True, 2.5, "9", None])
def test_local_suspect_outside_range_never_changes_local_state(bad):
    m, beacon, rpc, _ = membership(incarnation=2)
    reply = m._on_ping("192.168.1.9", {"suspect": bad})
    assert reply["incarnation"] == 2
    assert beacon.local.incarnation == 2 and beacon.announced == []


def test_local_suspect_below_current_incarnation_is_ignored():
    m, beacon, rpc, _ = membership(incarnation=7)
    m._on_ping("192.168.1.9", {"suspect": 5})
    assert beacon.local.incarnation == 7 and beacon.announced == []


def test_ack_refutation_must_be_a_higher_in_range_counter():
    m, beacon, rpc, _ = membership(incarnation=2)
    member = seed_member(m, incarnation=5)
    m._probe(member, lambda _alive: None, timeout=1.0, suspect_incarnation=5)
    # An out-of-range acknowledgement cannot poison the peer's counter.
    rpc.reply({"node_id": PEER, "boot_id": PEER_BOOT, "incarnation": MAX + 1}, None)
    assert (member.incarnation, m.stats.refutations) == (5, 0)
    # An equal or lower counter is not a refutation either.
    rpc.reply({"node_id": PEER, "boot_id": PEER_BOOT, "incarnation": 5}, None)
    assert (member.incarnation, m.stats.refutations) == (5, 0)
    # A genuine higher in-range counter is accepted and reported.
    rpc.reply({"node_id": PEER, "boot_id": PEER_BOOT, "incarnation": 9}, None)
    assert (member.incarnation, m.stats.refutations) == (9, 1)
