"""Concurrent add/remove membership vs election safety (#1229, tests only).

Two proposals race from the same committed epoch. A voter durably
acknowledges at most one proposal per epoch; enumerating every assignment
(including unanswered voters) shows at most one transition reaches a joint
quorum. Negative control: a voter that acknowledges both lets both commit.
"""
from itertools import product

import pytest

from mesh_roles import (
    VoteRequest, VoteState, VoterConfig, VoterTransition, consider_vote,
    election_majority, transition_quorum,
)

ROOM = "a" * 32


def ids(n, start=1):
    return [f"{i:032x}" for i in range(start, start + n)]


def racing(count):
    old = ids(count)
    add = VoterTransition(ROOM, 1, 2, frozenset(old), frozenset(old + ids(1, 100)))
    remove = VoterTransition(ROOM, 1, 2, frozenset(old), frozenset(old[1:]))
    return old, add, remove


def committed(transitions, acks_by_voter):
    return [t for t in transitions
            if transition_quorum(t, [v for v, a in acks_by_voter.items() if t in a])]


@pytest.mark.parametrize("count", [3, 5])
def test_concurrent_add_and_remove_cannot_both_commit(count):
    old, add, remove = racing(count)
    joiner = ids(1, 100)[0]
    # Each old voter acks add, remove or neither; the joiner acks add or not.
    for choice in product((None, add, remove), repeat=count):
        for joiner_acks in (False, True):
            acks = {v: ({c} if c else set()) for v, c in zip(old, choice)}
            acks[joiner] = {add} if joiner_acks else set()
            assert len(committed([add, remove], acks)) <= 1, (choice, joiner_acks)


def test_negative_control_double_acknowledgement_commits_both():
    old, add, remove = racing(3)
    joiner = ids(1, 100)[0]
    acks = {v: {add, remove} for v in old}
    acks[joiner] = {add}
    assert committed([add, remove], acks) == [add, remove]


@pytest.mark.parametrize("count", [3, 5])
def test_removed_voter_grants_do_not_elect_in_the_next_epoch(count):
    old = ids(count)
    new_cfg = VoterConfig(ROOM, 2, frozenset(old[1:]))
    old_cfg = VoterConfig(ROOM, 1, frozenset(old))
    candidate = old[1]
    stale = VoteRequest(ROOM, 1, 3, candidate, 0, 0)
    fresh = VoteRequest(ROOM, 2, 3, candidate, 0, 0)
    # Every old voter (incl. the removed one) granted in epoch 1 ...
    stale_grants = [(v, stale) for v in old]
    assert election_majority(old_cfg, stale, stale_grants)
    # ... which never counts toward the new epoch, and the removed voter's
    # grant for the new epoch is not a member grant.
    assert not election_majority(new_cfg, fresh, stale_grants)
    removed_grant = [(old[0], fresh)]
    assert not election_majority(new_cfg, fresh, removed_grant * 10)
    assert election_majority(new_cfg, fresh, [(v, fresh) for v in old[1:]])


def test_voter_state_from_old_epoch_refuses_new_epoch_request():
    old = ids(3)
    cfg = VoterConfig(ROOM, 1, frozenset(old))
    state = VoteState(ROOM, 1)
    request = VoteRequest(ROOM, 2, 1, old[1], 0, 0)
    new_state, granted = consider_vote(
        cfg, state, request, local_voter=old[0], authenticated_sender=old[1],
        local_log_term=0, local_log_index=0)
    assert not granted and new_state == state
