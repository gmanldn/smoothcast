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


@pytest.mark.parametrize("count", [1, 2, 3, 5, 20])
def test_asymmetric_delivery_has_no_conflicting_same_term_majorities(count):
    """Deterministic partition schedule exercises required voter-set sizes.

    Voters see candidates in different orders, and selected requests are lost.
    Each vote transition persists before the next delivery, as on restart.
    This is a focused schedule check, not the exhaustive cross-product model.
    """
    config, voters, requests = scenario(count)
    candidates = list(dict.fromkeys(request.candidate for request in requests
                                    if request.term == 1))
    receipts = {candidate: [] for candidate in candidates}
    for voter_index, voter in enumerate(voters):
        state = VoteState(config.room_id, config.epoch)
        order = candidates if voter_index % 2 == 0 else list(reversed(candidates))
        for candidate_index, candidate in enumerate(order):
            # Simulate asymmetric packet loss without changing voter state.
            if (voter_index + candidate_index) % 4 == 0:
                continue
            request = next(r for r in requests
                           if r.term == 1 and r.candidate == candidate)
            state, granted = consider_vote(
                config, state, request, local_voter=voter,
                authenticated_sender=candidate, local_log_term=0, local_log_index=0)
            if granted:
                receipts[candidate].append((voter, request))

    winners = [candidate for candidate, grants in receipts.items()
               if election_majority(config, next(
                   r for r in requests if r.term == 1 and r.candidate == candidate), grants)]
    assert len(winners) <= 1, (count, receipts)


# --- Cluster scenarios (#1229): partitions, stale candidates, heal, reconfig ---

def _cluster(count):
    voters = tuple(f"{i:032x}" for i in range(1, count + 1))
    config = VoterConfig("a" * 32, 1, frozenset(voters))
    return config, voters, {v: VoteState(config.room_id, config.epoch) for v in voters}


def _elect(config, states, logs, candidate, term, reachable):
    """Candidate asks `reachable` voters; return (won, grants). Mutates states."""
    request = VoteRequest(config.room_id, config.epoch, term, candidate, *logs[candidate])
    grants = []
    for voter in reachable:
        states[voter], granted = consider_vote(
            config, states[voter], request, local_voter=voter,
            authenticated_sender=candidate,
            local_log_term=logs[voter][0], local_log_index=logs[voter][1])
        if granted:
            grants.append((voter, request))
    return election_majority(config, request, grants), request


@pytest.mark.parametrize("count", [3, 5, 20])
def test_minority_partition_cannot_elect_and_majority_side_can(count):
    config, voters, states = _cluster(count)
    logs = {v: (0, 0) for v in voters}
    minority = voters[: (count - 1) // 2]
    majority = voters[(count - 1) // 2:]
    won, _ = _elect(config, states, logs, minority[0], 1, minority)
    assert not won  # minority stays read-only; no auto-shrink of the voter set
    won, _ = _elect(config, states, logs, majority[0], 2, majority)
    assert won


@pytest.mark.parametrize("count", [1, 2, 3, 5, 20])
def test_stale_candidate_loses_even_at_a_higher_term_then_heal_converges(count):
    config, voters, states = _cluster(count)
    stale = voters[0]
    # Everyone but the stale candidate has a committed entry at term 1.
    logs = {v: (1, 3) for v in voters}
    logs[stale] = (0, 0)
    # A voter holding a term-1 entry has necessarily durably seen term 1.
    states = {v: replace(s, term=1) for v, s in states.items()}
    won, _ = _elect(config, states, logs, stale, 5, voters)
    # A single voter is its own (stale) log: it can only win unopposed.
    assert won == (count == 1)
    if count > 1:
        fresh = voters[1]
        won, _ = _elect(config, states, logs, fresh, 6, voters)
        assert won  # heal: up-to-date candidate wins at the higher term
        # Old stale term cannot be replayed to depose it.
        won, _ = _elect(config, states, logs, stale, 5, voters)
        assert not won


@pytest.mark.parametrize("count", [3, 5, 20])
def test_one_vote_per_term_survives_restart_and_replay(count):
    config, voters, states = _cluster(count)
    logs = {v: (0, 0) for v in voters}
    a, b = voters[0], voters[1]
    won_a, req_a = _elect(config, states, logs, a, 1, voters)
    assert won_a
    # Voters restart with their durable state and see a rival and a replay.
    won_b, _ = _elect(config, states, logs, b, 1, voters)
    assert not won_b
    again, _ = _elect(config, states, logs, a, 1, voters)
    assert again  # idempotent replay of the same request is not a new vote
    assert all(s.voted_for == a for s in states.values())


def test_two_voter_config_losing_one_node_stays_read_only_until_fenced_recovery():
    config, voters, states = _cluster(2)
    logs = {v: (0, 0) for v in voters}
    survivor = voters[0]
    won, _ = _elect(config, states, logs, survivor, 1, [survivor])
    assert not won
    # Shrinking the voter set needs authorization from every committed voter.
    from mesh_roles import begin_transition
    with pytest.raises(ValueError):
        begin_transition(config, new_voters=frozenset({survivor}), next_epoch=2,
                         authorized_by=[survivor])


def test_grants_from_another_epoch_never_count_after_membership_change():
    from mesh_roles import begin_transition, transition_quorum
    config, voters, states = _cluster(3)
    logs = {v: (0, 0) for v in voters}
    won, old_request = _elect(config, states, logs, voters[0], 1, voters)
    assert won
    newcomer = "f" * 32
    transition = begin_transition(config, new_voters=frozenset(voters) | {newcomer},
                                  next_epoch=2, authorized_by=voters)
    new_config = VoterConfig(config.room_id, 2, transition.new_voters)
    stale_grants = [(v, old_request) for v in voters]
    new_request = replace(old_request, config_epoch=2, term=2)
    assert not election_majority(new_config, new_request, stale_grants)
    # Joint consensus: a majority of only the old set is not enough.
    assert not transition_quorum(transition, voters[:2])
    assert transition_quorum(transition, voters[:2] + (newcomer, voters[2]))


def test_fenced_recovery_needs_operator_fencing_and_new_epoch_and_isolates_old_grants():
    from mesh_roles import fenced_recovery_config
    config, voters, states = _cluster(3)
    logs = {v: (0, 0) for v in voters}
    won, old_request = _elect(config, states, logs, voters[0], 1, voters)
    assert won
    keep, gone = voters[:1], voters[1:]
    ok = dict(survivors=keep, fenced_removed=gone, operator_approved=True, next_epoch=2)
    for bad in (dict(operator_approved=False), dict(operator_approved=1),
                dict(fenced_removed=gone[:1]), dict(fenced_removed=voters),
                dict(survivors=("f" * 32,)), dict(survivors=()),
                dict(survivors=voters, fenced_removed=()), dict(next_epoch=3)):
        with pytest.raises(ValueError):
            fenced_recovery_config(config, **{**ok, **bad})
    recovered = fenced_recovery_config(config, **ok)
    assert (recovered.epoch, recovered.voters) == (2, frozenset(keep))
    # Old-epoch grants (even from the full old set) never elect in the new epoch.
    request = replace(old_request, config_epoch=2, term=2)
    assert not election_majority(recovered, request, [(v, old_request) for v in voters])
    # A removed (fenced) voter can no longer win or vote in the new configuration.
    assert not election_majority(
        recovered, replace(request, candidate=gone[0]), [(gone[0], replace(request, candidate=gone[0]))])
