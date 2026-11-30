"""Bounded election safety model (#1246, first slice).

Fixed committed membership, two terms, at most two eligible candidates.
Independently enumerate every delivery order/subset at each voter; omitted
messages model asymmetric partitions or loss. Restart after each delivery
preserves durable term/vote. Only vote grants are abstracted as delivered
receipts: further receipt loss cannot create a majority. This is not a proof
of journal replication, reconfiguration, current leader leases or execution.
"""
from dataclasses import replace
from itertools import permutations, product

import pytest

from mesh_roles import VoteRequest, VoteState, VoterConfig, consider_vote, election_majority


def scenario(count):
    voters = tuple(f"{i:032x}" for i in range(1, count + 1))
    config = VoterConfig("a" * 32, 1, frozenset(voters))
    requests = tuple(VoteRequest(config.room_id, config.epoch, term, candidate, 0, 0)
                     for term in (1, 2) for candidate in voters[:2])
    return config, voters, requests


def histories(config, voter, requests, *, forget_vote=False):
    """Explore all partial permutations of authenticated vote requests."""
    outcomes = set()
    for length in range(len(requests) + 1):
        for order in permutations(range(len(requests)), length):
            state = VoteState(config.room_id, config.epoch)
            grants = 0
            for i in order:
                request = requests[i]
                state, granted = consider_vote(
                    config, state, request, local_voter=voter,
                    authenticated_sender=request.candidate,
                    local_log_term=0, local_log_index=0)
                if granted:
                    grants |= 1 << i
                # Explicit restart boundary; the negative control forgets
                # only the persisted vote, not the term.
                state = replace(state, voted_for=None if forget_vote else state.voted_for)
            if not forget_vote:
                for i in order:
                    request = requests[i]
                    replay_state, granted = consider_vote(
                        config, state, request, local_voter=voter,
                        authenticated_sender=request.candidate,
                        local_log_term=0, local_log_index=0)
                    assert replay_state == state
                    assert not granted or grants & (1 << i)
            outcomes.add(grants)
    return sorted(outcomes)


def conflicting_majorities(count, *, forget_vote=False):
    config, voters, requests = scenario(count)
    options = [histories(config, voter, requests, forget_vote=forget_vote)
               for voter in voters]
    examined = 0
    for masks in product(*options):
        examined += 1
        winners = {}
        for i, request in enumerate(requests):
            receipts = [(voter, request) for voter, mask in zip(voters, masks)
                        if mask & (1 << i)]
            majority = election_majority(config, request, receipts + receipts)
            # Independent cardinality oracle; duplicate delivery cannot help.
            assert majority == (len(receipts) > count // 2)
            if majority:
                winners.setdefault(request.term, []).append(request.candidate)
        if any(len(candidates) > 1 for candidates in winners.values()):
            return examined, masks
    return examined, None


@pytest.mark.parametrize("count", [1, 2, 3])
def test_fixed_configuration_never_elects_two_candidates_in_same_term(count):
    examined, conflict = conflicting_majorities(count)
    assert examined > 0
    assert conflict is None, (count, conflict)


def test_negative_control_losing_durable_vote_detects_split_brain():
    examined, conflict = conflicting_majorities(3, forget_vote=True)
    assert examined > 0
    assert conflict is not None
