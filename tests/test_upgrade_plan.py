"""Pure rolling-upgrade admission plan (#1245 slice 1)."""
from __future__ import annotations

import pytest

from upgrade_plan import (
    NodeState, StagedBuild, admit_step, choose_successor, verify_staged,
)

SHA = "a" * 40


def node(node_id, *, healthy=True, staged=SHA, voter=True,
         writer=False, receiver=False, sole=False, log=0):
    return NodeState(node_id, healthy, staged, voter, writer, receiver, sole, log)


def admit(nodes, target_id="n2", **kwargs):
    return admit_step(tuple(nodes), target_id, expected_sha=SHA, **kwargs)


def test_a_healthy_staged_voter_is_admitted_when_a_majority_remains():
    result = admit([node("n1"), node("n2"), node("n3")])
    assert result.allowed and result.code == "allowed"


def test_a_non_voter_is_admitted_without_affecting_quorum():
    result = admit([node("n1"), node("n2", voter=False)])
    assert result.allowed


def test_unknown_node_is_refused():
    assert admit([node("n1")], target_id="missing").code == "unknown_node"


def test_unhealthy_node_is_refused():
    result = admit([node("n1"), node("n2", healthy=False), node("n3")])
    assert result.code == "node_unhealthy"


@pytest.mark.parametrize("staged,expected", [
    (None, SHA), (SHA, None), (SHA, "b" * 40), ("b" * 40, SHA),
])
def test_unverified_build_is_refused(staged, expected):
    result = admit_step((node("n1"), node("n2", staged=staged), node("n3")),
                        "n2", expected_sha=expected)
    assert result.code == "sha_not_verified"


@pytest.mark.parametrize("voters", [1, 2])
def test_singleton_and_two_voter_groups_cannot_lose_a_voter(voters):
    nodes = [node(f"n{i}") for i in range(1, voters + 1)]
    result = admit(nodes, target_id="n1")
    assert result.code == "quorum_at_risk"


def test_three_voter_group_refuses_when_a_peer_is_down():
    result = admit([node("n1"), node("n2"), node("n3", healthy=False)])
    assert result.code == "quorum_at_risk"


def test_active_receiver_owner_is_refused_until_handed_over():
    nodes = [node("n1"), node("n2", receiver=True), node("n3")]
    assert admit(nodes).code == "active_receiver_owned"
    assert admit(nodes, safe_override=True).code == "active_receiver_owned"


def test_sole_source_is_refused_until_handed_over():
    nodes = [node("n1"), node("n2", sole=True), node("n3")]
    assert admit(nodes).code == "sole_source"
    assert admit(nodes, safe_override=True).code == "sole_source"


def test_writer_is_deferred_until_leadership_transfer():
    nodes = [node("n1"), node("n2", writer=True), node("n3")]
    assert admit(nodes).code == "writer_needs_transfer"
    assert admit(nodes, safe_override=True).code == "writer_needs_transfer"


@pytest.mark.parametrize("nodes,target_id,expected", [
    ([node("n1")], "missing", "unknown_node"),
    ([node("n1"), node("n2", healthy=False), node("n3")], "n2", "node_unhealthy"),
])
def test_safe_override_never_bypasses_a_hard_refusal(nodes, target_id, expected):
    assert admit(nodes, target_id=target_id, safe_override=True).code == expected


def test_successor_is_the_most_caught_up_healthy_voter():
    nodes = [node("n1", log=9), node("n2", log=7), node("n3", log=5)]
    assert choose_successor(nodes, writer_id="n1", committed_index=5).node_id == "n2"


def test_successor_ties_break_on_node_id():
    nodes = [node("n3", log=8), node("n1", log=8)]
    assert choose_successor(nodes, writer_id="n9", committed_index=0).node_id == "n1"


def test_successor_excludes_writer_unhealthy_non_voters_and_stale_nodes():
    nodes = [node("writer", log=10), node("down", log=10, healthy=False),
             node("cnode", log=10, voter=False), node("stale", log=4),
             node("good", log=6)]
    assert choose_successor(nodes, writer_id="writer", committed_index=5).node_id == "good"


def test_successor_is_none_without_an_eligible_voter():
    nodes = [node("writer", log=10), node("stale", log=1)]
    assert choose_successor(nodes, writer_id="writer", committed_index=5) is None
    assert choose_successor([node("writer", log=10)], writer_id="writer",
                            committed_index=0) is None


def test_staged_build_is_verified_by_exact_sha_and_schema():
    assert verify_staged(StagedBuild(SHA, 3), expected_sha=SHA,
                         committed_schema=3).allowed
    assert verify_staged(StagedBuild(SHA, 4), expected_sha=SHA,
                         committed_schema=3).allowed          # forward migration


@pytest.mark.parametrize("build,expected_sha", [
    (None, SHA), ("not-a-build", SHA), (None, None), (None, ""),
])
def test_unverifiable_staged_build_is_refused(build, expected_sha):
    assert verify_staged(build, expected_sha=expected_sha,
                         committed_schema=3).code == "sha_not_verified"


def test_staged_build_with_an_older_schema_is_refused():
    assert verify_staged(StagedBuild("b" * 40, 2), expected_sha=SHA,
                         committed_schema=3).code == "sha_not_verified"
    assert verify_staged(StagedBuild(SHA, 2), expected_sha=SHA,
                         committed_schema=3).code == "schema_regression"


def test_duplicate_voter_cannot_inflate_majority():
    nodes = [node("n1"), node("n2"), node("n3", healthy=False), node("n1")]
    assert admit(nodes).code == "invalid_mesh_view"
    assert choose_successor(nodes, writer_id="n2", committed_index=0) is None


def test_multiple_writers_are_not_a_valid_view():
    nodes = [node("n1", writer=True), node("n2"), node("n3", writer=True)]
    assert admit(nodes).code == "invalid_mesh_view"


def test_only_singleton_maintenance_can_waive_quorum():
    assert admit([node("n2")], safe_override=True).allowed
    assert admit([node("n1"), node("n2")], safe_override=True).code == "quorum_at_risk"
    assert admit([node("n2", writer=True)], safe_override=True).code == "writer_needs_transfer"
    assert admit([node("n2")], safe_override="yes").code == "quorum_at_risk"


@pytest.mark.parametrize("bad", [node("", log=0), node("n1", healthy=1),
                                  node("n1", log=-1), node("n1", log=True)])
def test_malformed_membership_is_refused(bad):
    assert admit([bad, node("n2"), node("n3")]).code == "invalid_mesh_view"


def test_matching_but_invalid_sha_cannot_admit_upgrade():
    assert admit_step((node("n2", staged="invalid"),), "n2",
                      expected_sha="invalid", safe_override=True).code == "sha_not_verified"
    assert not verify_staged(StagedBuild("invalid", 3), expected_sha="invalid",
                             committed_schema=3).allowed
    assert not verify_staged(StagedBuild(SHA, -1), expected_sha=SHA,
                             committed_schema=-1).allowed


def test_nonvoter_cannot_activate_without_an_authoritative_majority():
    nodes = [node("n1"), node("n2", healthy=False), node("n3", healthy=False),
             node("client", voter=False)]
    assert admit(nodes, target_id="client").code == "quorum_at_risk"
    assert admit(nodes, target_id="client", safe_override=True).code == "quorum_at_risk"
    assert admit([node("client", voter=False)], target_id="client").code == "quorum_at_risk"


def test_observed_drain_blocks_even_a_safe_second_activation():
    from dataclasses import replace

    nodes = [node("n1"), node("n2"), node("n3"),
             replace(node("client", voter=False), draining=True)]
    assert admit(nodes).code == "drain_in_progress"
    assert admit(nodes, target_id="client", safe_override=True).code == "drain_in_progress"
    assert admit([replace(n, draining=False) for n in nodes]).allowed


def test_draining_voter_is_not_a_leadership_successor():
    from dataclasses import replace

    nodes = (node("writer", log=10), replace(node("draining", log=12), draining=True),
             node("ready", log=10))
    assert choose_successor(nodes, writer_id="writer", committed_index=10).node_id == "ready"
    assert choose_successor(nodes[:2], writer_id="writer", committed_index=10) is None
