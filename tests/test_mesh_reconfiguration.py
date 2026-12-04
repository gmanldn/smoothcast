"""Pure voter configuration transition contract."""
import pytest

from mesh_roles import (
    VoterConfig, VoterTransition, begin_transition, transition_quorum,
)

ROOM = "a" * 32
OLD = frozenset({"a" * 32, "b" * 32, "c" * 32})
NEW = frozenset({"b" * 32, "c" * 32, "d" * 32})


def test_transition_requires_exactly_next_epoch_and_old_config_quorum():
    old = VoterConfig(ROOM, 4, OLD)
    request = begin_transition(old, new_voters=NEW, next_epoch=5,
                               authorized_by={"a" * 32, "b" * 32})
    assert request == VoterTransition(ROOM, 4, 5, OLD, NEW)
    # Old-voter authorization opens the proposal. Only a joint quorum can
    # approve the transition itself. Member C can be offline throughout.
    assert not transition_quorum(request, {"a" * 32, "b" * 32})
    assert transition_quorum(request, {"a" * 32, "b" * 32, "d" * 32})
    with pytest.raises(ValueError):
        begin_transition(old, new_voters=NEW, next_epoch=6, authorized_by=OLD)


@pytest.mark.parametrize("acknowledgements", [
    ["a" * 32, "a" * 32],
    ["a" * 32, "d" * 32],
    ["a" * 32, "b" * 32, "d" * 32],
])
def test_transition_requires_distinct_old_voter_authorizations(acknowledgements):
    with pytest.raises(ValueError):
        begin_transition(VoterConfig(ROOM, 4, OLD), new_voters=NEW, next_epoch=5,
                         authorized_by=acknowledgements)


def test_joint_quorum_requires_majority_of_both_fixed_sets():
    transition = VoterTransition(ROOM, 4, 5, OLD, NEW)
    assert transition_quorum(transition, {"b" * 32, "c" * 32})
    assert not transition_quorum(transition, {"a" * 32, "d" * 32})
    assert not transition_quorum(transition, {"a" * 32, "b" * 32})
    assert not transition_quorum(transition, {"b" * 32, "d" * 32, "x" * 32})


@pytest.mark.parametrize("voters", [
    frozenset(), frozenset({"bad"}), OLD,
])
def test_transition_rejects_invalid_or_empty_sets(voters):
    with pytest.raises(ValueError):
        VoterTransition(ROOM, 4, 5, OLD, voters)


def test_transition_rejects_noncanonical_room_identity():
    with pytest.raises(ValueError):
        VoterTransition("A" * 32, 4, 5, OLD, NEW)
