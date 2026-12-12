"""Deterministic datagram reorder and duplication faults (#5103).

The oracle is independent of the mesh implementation: the harness itself must
deliver a duplicated datagram twice and be able to deliver arrivals out of send
order, while the real beacon/membership/replication stack must still converge to
exactly one record per node and keep its egress budget. Everything runs on the
virtual clock with a seeded RNG; no sockets, threads, sleeps or real LAN.
"""
from __future__ import annotations

from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_sim as ms
from mesh_full_node import FullNode


def wire(*, reorder_ms=0, duplicate=0.0, latency_ms=1, jitter_ms=0):
    """Two attached transports and the arrival journal of the second one."""
    clock = ms.SimClock()
    net = ms.SimNetwork(clock, random.Random(5103))
    net.default_link = ms.LinkProfile(latency_ms, jitter_ms, 0.0, None,
                                      reorder_ms, duplicate)
    sender = net.attach("192.168.1.1")
    receiver = net.attach("192.168.1.2")
    arrivals = []
    receiver.set_datagram_handler(lambda d: arrivals.append((clock.now_ms, d.payload)))
    return clock, net, sender, arrivals


def test_default_link_delivers_each_datagram_once_in_order():
    clock, _net, sender, arrivals = wire()
    for index in range(5):
        sender.send_unicast("192.168.1.2", bytes([index]))
    clock.advance_ms(50)
    assert arrivals == [(1, bytes([index])) for index in range(5)]


def test_duplication_delivers_a_second_datagram_and_accounts_for_it():
    clock, net, sender, arrivals = wire(duplicate=1.0)
    sender.send_unicast("192.168.1.2", b"one")
    clock.advance_ms(50)
    assert [payload for _at, payload in arrivals] == [b"one", b"one"]
    assert net.stats["192.168.1.2"].recv_msgs == 2
    assert [kind for _at, kind, _src, _dst, _size in net.log].count("duplicate") == 1


def test_reordering_can_deliver_a_later_datagram_first():
    clock, _net, sender, arrivals = wire(reorder_ms=40)
    for index in range(12):
        sender.send_unicast("192.168.1.2", bytes([index]))
    clock.advance_ms(200)
    order = [payload[0] for _at, payload in arrivals]
    assert sorted(order) == list(range(12))
    assert order != list(range(12))          # independent delays really overtake


def test_faults_are_seeded_and_reproducible():
    def run():
        clock, _net, sender, arrivals = wire(reorder_ms=25, duplicate=0.5)
        for index in range(20):
            sender.send_unicast("192.168.1.2", bytes([index]))
        clock.advance_ms(200)
        return arrivals
    assert run() == run()


def test_set_faults_keeps_existing_link_properties_and_rejects_nonsense():
    world = ms.SimWorld(5103, FullNode)
    world.set_loss(0.25)
    world.set_faults(reorder_ms=30, duplicate=0.2)
    link = world.net.default_link
    assert (link.latency_ms, link.jitter_ms, link.loss) == (2, 1, 0.25)
    assert (link.reorder_ms, link.duplicate) == (30, 0.2)
    for bad in ({"reorder_ms": -1}, {"reorder_ms": 1001}, {"reorder_ms": 1.5},
                {"duplicate": -0.1}, {"duplicate": 1.1}, {"duplicate": "half"}):
        with pytest.raises(ValueError):
            world.set_faults(**bad)


def test_real_mesh_stack_converges_under_reorder_and_duplication():
    world = ms.SimWorld(5103, FullNode)
    world.set_faults(reorder_ms=30, duplicate=0.35)
    world.join(5)
    assert world.run_until(world.converged, 20.0) is not None
    expected = world.expected_digest()
    assert len(expected) == 5
    for handle in world.running():
        records = handle.node.records()
        assert records == expected                      # one record per node, no duplicate
    assert world.net.stats  # duplicated datagrams were really accounted


def test_real_mesh_stack_stays_within_egress_budget_under_faults():
    world = ms.SimWorld(5103, FullNode)
    world.set_faults(reorder_ms=20, duplicate=0.25)
    world.join(5)
    assert world.run_until(world.converged, 20.0) is not None
    world.run(3)
    for handle in world.running():
        assert world.net.egress_bytes_per_s(handle.address, 3) < ms.BUDGETS[
            "egress_bytes_per_s_at_20_nodes"] * 5


def test_real_mesh_stack_partition_heal_under_loss_reorder_duplication():
    """Partitioned halves diverge, then reconverge to one record per node."""
    world = ms.SimWorld(5103, FullNode)
    world.set_loss(0.1)
    world.set_faults(reorder_ms=25, duplicate=0.3)
    nodes = world.join(6)
    assert world.run_until(world.converged, 40.0) is not None
    world.partition(nodes[:3], nodes[3:])
    world.run(15)
    assert not world.converged()   # no cross-partition leakage while split
    world.heal()
    assert world.run_until(world.converged, 40.0) is not None
    expected = world.expected_digest()
    assert len(expected) == 6
    for handle in world.running():
        assert handle.node.records() == expected
    assert world.check_invariants() == []


def test_same_seed_reproduces_the_faulty_partition_scenario():
    def digest():
        world = ms.SimWorld(77, FullNode)
        world.set_loss(0.1)
        world.set_faults(reorder_ms=25, duplicate=0.3)
        nodes = world.join(4)
        world.run(10)
        world.partition(nodes[:2], nodes[2:])
        world.run(10)
        world.heal()
        world.run(20)
        return sorted(world.expected_digest().items()), world.net.stats
    assert digest() == digest()
