"""Virtual hardware lab: partition/restart/replay through the real mesh stack.

SimWorld supplies only clocks and transports. FullNode runs production
beacon, membership, RPC, replication and view publication. No real LAN.
"""
from itertools import product

import pytest

from mesh_full_node import FullNode
from mesh_sim import SimWorld


CASES = tuple(product((2, 5, 20), (0.0, 0.1)))


def observations(handle):
    return {(owner, target.id)
            for owner, target in handle.node.publisher.view.targets()}


def assert_exact_views(world, expected):
    """Independent ownership oracle, not only agreement between replicas."""
    live = world.running()
    assert live
    expected_ids = {handle.node_id for handle in live}
    for handle in live:
        view = handle.node.publisher.view
        assert {record.node_id for record in view.nodes} == expected_ids
        assert len(view.nodes) == len(expected_ids)
        assert observations(handle) == expected
        for peer in live:
            assert view.node(peer.node_id).boot_id == peer.boot_id
    assert len({h.node.publisher.view.fingerprint() for h in live}) == 1
    assert world.check_invariants() == []


def replay(world, sender, receiver, records):
    replies = []
    sender.node.rpc.call(
        receiver.address, "push",
        {"hello": sender.node.replicator.hello.wire(), "records": records},
        lambda reply, error: replies.append((reply, error)), 2,
    )
    assert world.run_until(lambda: bool(replies), 3) is not None
    assert len(replies) == 1
    reply, error = replies[0]
    assert error is None
    assert reply["accepted"] == 0


@pytest.mark.parametrize("count,loss", CASES)
def test_partition_restart_and_stale_boot_replay(count, loss):
    seed = 5129 + count + int(loss * 100)
    world = SimWorld(seed, FullNode)
    nodes = world.join(count)
    world.assert_converged(5000)
    world.run(3)
    left, right = nodes[:count // 2], nodes[count // 2:]
    restarted = right[-1]
    expected = set()
    for index, node in enumerate(nodes):
        target = f"initial-{index}"
        world.add_target(node, target)
        expected.add((node.node_id, target))
    # Increase the old boot's revision: the new boot must win even when
    # its numeric revision is lower.
    for index in range(4):
        target = f"obsolete-{index}"
        world.add_target(restarted, target)
        expected.add((restarted.node_id, target))
    world.assert_converged(10000)
    assert_exact_views(world, expected)
    old = restarted.node.state.own.to_wire()
    old_boot = restarted.boot_id

    world.set_loss(loss)
    world.partition(left, right)
    world.add_target(left[0], "left-partition")
    expected.add((left[0].node_id, "left-partition"))
    world.run(25)
    # A partition must actually block cross-group delivery.
    assert "left-partition" not in restarted.node.target_ids()
    world.restart(restarted)
    assert restarted.boot_id != old_boot
    expected = {pair for pair in expected if pair[0] != restarted.node_id}
    world.add_target(restarted, "new-boot")
    expected.add((restarted.node_id, "new-boot"))
    world.run(15)
    assert "new-boot" not in left[0].node.target_ids()

    world.heal()
    world.set_loss(0)
    # Recovery allowance is a simulation scenario bound, not a measured
    # physical-network SLO or a relaxation of existing performance gates.
    assert world.time_to_converge(15) is not None, world.describe_divergence()
    assert_exact_views(world, expected)
    fresh = restarted.node.state.own.to_wire()
    assert old["rev"] > fresh["rev"]
    before = left[0].node.publisher.view.fingerprint()
    # Deliver stale and duplicate records through the production RPC path,
    # not directly to the state object's accept method.
    replay(world, restarted, left[0], [old, fresh, old, fresh])
    world.run(1)
    assert left[0].node.publisher.view.fingerprint() == before
    assert_exact_views(world, expected)
    assert world.net.stats[left[0].address].recv_msgs > 0
