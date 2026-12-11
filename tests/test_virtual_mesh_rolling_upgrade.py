"""Virtual rolling upgrade: restart every node in turn under a hostile LAN host.

SimWorld supplies only clocks and transports; FullNode runs the production
beacon, membership, RPC, replication and view publication. No real LAN.

Checks the product promise behind seamless updates: while nodes are replaced
one at a time the rest of the mesh keeps exact membership, never declares a
healthy bystander down, and an unauthenticated host forging membership pings
cannot move any node's incarnation. Virtual timings are simulation evidence,
not SLO or hardware qualification.
"""
import pytest

import mesh_membership as mem
import mesh_model
from mesh_full_node import FullNode
from mesh_rpc import RpcRouter
from mesh_sim import SimWorld


def view_ids(handle):
    return {record.node_id for record in handle.node.publisher.view.nodes}


def observations(handle):
    return {(owner, target.id)
            for owner, target in handle.node.publisher.view.targets()}


def assert_exact(world, expected):
    live = world.running()
    expected_ids = {h.node_id for h in live}
    for handle in live:
        view = handle.node.publisher.view
        assert view_ids(handle) == expected_ids
        assert observations(handle) == expected
        for peer in live:
            assert view.node(peer.node_id).boot_id == peer.boot_id
    assert len({h.node.publisher.view.fingerprint() for h in live}) == 1
    assert world.check_invariants() == []


class Forger:
    """A LAN host with no identity that sends membership pings with forged data."""

    def __init__(self, world):
        self.rpc = RpcRouter(world.net.attach("10.9.9.9"), authorize=lambda *_: True,
                             clock=world.clock)
        self.world = world

    def flood(self, victims, *, suspect):
        replies = []
        for victim in victims:
            for value in (suspect, mesh_model._MAX_COUNTER - 1, 2 ** 70, -1, "x", None):
                self.rpc.call(victim.address, "ping", {"suspect": value},
                              lambda reply, error: replies.append((reply, error)), 2)
        self.world.run(1)
        return replies


def collateral_downs(handle, start, restarting):
    return [event.node_id for event in handle.node.membership_events[start:]
            if isinstance(event, mem.NodeDown) and event.node_id != restarting]


@pytest.mark.parametrize("count", (2, 5, 20))
def test_rolling_upgrade_keeps_exact_membership_under_forged_pings(count):
    world = SimWorld(5103 + count, FullNode)
    nodes = world.join(count)
    world.assert_converged(5000)
    world.run(3)
    expected = set()
    for index, node in enumerate(nodes):
        world.add_target(node, f"tv-{index}")
        expected.add((node.node_id, f"tv-{index}"))
    world.assert_converged(10000)
    assert_exact(world, expected)
    forger = Forger(world)

    for step, restarting in enumerate(nodes):
        bystanders = [h for h in nodes if h is not restarting]
        marks = {h.name: len(h.node.membership_events) for h in bystanders}
        incarnations = {h.name: h.node.local.incarnation for h in bystanders}
        old_boot = restarting.boot_id

        # Graceful stop, a short gap while the replacement starts, then the new boot.
        world.stop(restarting, clean=True)
        forger.flood(bystanders, suspect=incarnations[bystanders[0].name] + 1000)
        world.run(3)
        world.start(restarting)
        assert restarting.boot_id != old_boot
        expected = {pair for pair in expected if pair[0] != restarting.node_id}
        world.add_target(restarting, f"tv-{restarting.name}-boot{restarting.boots}")
        expected.add((restarting.node_id, f"tv-{restarting.name}-boot{restarting.boots}"))
        forger.flood(bystanders, suspect=12345)
        assert world.time_to_converge(20) is not None, world.describe_divergence()
        assert_exact(world, expected)

        for handle in bystanders:
            # A forged value the node never announced must not move its incarnation
            # (an exact-value suspicion is indistinguishable from a genuine one and
            # is allowed to refute, one step at a time).
            assert handle.node.local.incarnation == incarnations[handle.name], step
            # Replacing one node must not make anyone suspect a healthy bystander.
            assert collateral_downs(handle, marks[handle.name], restarting.node_id) == []

    assert len(world.running()) == count
    assert world.net.stats[nodes[0].address].recv_msgs > 0


def test_rolling_upgrade_converges_on_a_lossy_network():
    world = SimWorld(5103 + 500, FullNode)
    nodes = world.join(5)
    world.assert_converged(5000)
    expected = set()
    for index, node in enumerate(nodes):
        world.add_target(node, f"tv-{index}")
        expected.add((node.node_id, f"tv-{index}"))
    world.assert_converged(10000)
    world.set_loss(0.1)
    for restarting in nodes:
        world.stop(restarting, clean=True)
        world.run(3)
        world.start(restarting)
        expected = {pair for pair in expected if pair[0] != restarting.node_id}
    world.set_loss(0)
    assert world.time_to_converge(30) is not None, world.describe_divergence()
    assert_exact(world, expected)
