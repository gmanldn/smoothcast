"""Deterministic rolling-upgrade simulation over the pure planner (#1245).

Drives admit_step/choose_successor through a whole fleet roll with no I/O and
asserts the invariants: a committed majority is healthy at every step, at most
one writer exists, and the writer hands over before it is rolled.
"""
from dataclasses import replace

import pytest

from upgrade_plan import NodeState, admit_step, choose_successor

SHA = "a" * 40


def fleet(voters, extra=0):
    nodes = [NodeState(f"n{i}", True, SHA, True, writer=(i == 0), log_index=10)
             for i in range(voters)]
    nodes += [NodeState(f"c{i}", True, SHA, False, log_index=10) for i in range(extra)]
    return tuple(nodes)


def majority_up(nodes):
    voters = [n for n in nodes if n.voter]
    return sum(n.healthy for n in voters) > len(voters) // 2


def roll(nodes):
    """Roll every node once; return the order rolled, or the node that blocked."""
    done = []
    pending = [n.node_id for n in nodes]
    guard = 0
    while pending and guard < 100:
        guard += 1
        progressed = False
        for nid in list(pending):
            adm = admit_step(nodes, nid, expected_sha=SHA)
            if not adm.allowed and adm.code == "writer_needs_transfer":
                succ = choose_successor(nodes, writer_id=nid, committed_index=10)
                assert succ is not None
                nodes = tuple(replace(n, writer=(n.node_id == succ.node_id)) for n in nodes)
                assert sum(n.writer for n in nodes) == 1
                adm = admit_step(nodes, nid, expected_sha=SHA)
            if not adm.allowed:
                continue
            down = tuple(replace(n, healthy=False) if n.node_id == nid else n for n in nodes)
            assert majority_up(down) and sum(n.writer for n in down) <= 1
            pending.remove(nid)
            done.append(nid)
            progressed = True
        if not progressed:
            return done, pending
    return done, pending


@pytest.mark.parametrize("voters", [3, 5])
def test_full_roll_keeps_majority_and_single_writer(voters):
    done, pending = roll(fleet(voters, extra=2))
    assert not pending and len(done) == voters + 2


def test_roll_is_deterministic():
    assert roll(fleet(5, 1)) == roll(fleet(5, 1))


@pytest.mark.parametrize("voters", [1, 2])
def test_small_groups_cannot_roll_a_voter_without_losing_quorum(voters):
    done, pending = roll(fleet(voters))
    assert pending, "a 1/2-voter group must block rather than drop quorum"


def test_concurrent_second_voter_down_is_refused():
    nodes = list(fleet(3))
    nodes[2] = replace(nodes[2], healthy=False)  # one voter already down
    assert admit_step(tuple(nodes), "n1", expected_sha=SHA).code == "quorum_at_risk"


def test_writer_cannot_roll_until_a_caught_up_successor_exists():
    nodes = tuple(replace(n, log_index=3) if n.node_id != "n0" else n for n in fleet(3))
    assert choose_successor(nodes, writer_id="n0", committed_index=10) is None
    assert admit_step(nodes, "n0", expected_sha=SHA).code == "writer_needs_transfer"


def test_five_voter_group_refuses_overlapping_drain_despite_spare_majority():
    nodes = fleet(5, extra=1)
    draining = tuple(replace(n, draining=True) if n.node_id == "n4" else n for n in nodes)
    assert admit_step(draining, "n3", expected_sha=SHA).code == "drain_in_progress"
    assert admit_step(draining, "c0", expected_sha=SHA).code == "drain_in_progress"
    assert admit_step(nodes, "n3", expected_sha=SHA).allowed
