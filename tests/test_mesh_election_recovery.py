"""p95 election-recovery measurement harness (#1229, tests only).

Seeded virtual-time model over the real vote rules: the primary dies at t=0,
survivors time out at a random point in [T, 2T), candidates request votes over
a jittered link, voters persist via consider_vote, split votes retry in the
next term. Measures time to the first majority and asserts safety (never two
winners in a term) and a p95 bound. Virtual time only; not a device number.
"""
import random

import pytest

from mesh_sim import percentile
from mesh_roles import VoteRequest, VoteState, VoterConfig, consider_vote, election_majority

ROOM = "a" * 32
TIMEOUT_MS = 1500
LINK_MS = (5, 60)
MAX_TERMS = 12


def recover(count, seed, *, loss=0.0):
    """Return (ms to first majority winner or None, winners-per-term)."""
    rng = random.Random(seed)
    voters = [f"{i:032x}" for i in range(1, count + 1)]
    config = VoterConfig(ROOM, 1, frozenset(voters))
    alive = voters[1:]  # voters[0] was the dead primary and cannot answer
    state = {v: VoteState(ROOM, 1) for v in alive}
    winners = {}
    now = 0
    for term in range(1, MAX_TERMS + 1):
        # Each survivor may start a candidacy this round at a random deadline.
        deadlines = sorted((now + TIMEOUT_MS + rng.randrange(TIMEOUT_MS), v) for v in alive)
        first = deadlines[0][0]
        starters = [(t, v) for t, v in deadlines if t - first < LINK_MS[0]]
        grants = {}
        finish = {}
        for start, cand in starters:
            req = VoteRequest(ROOM, 1, term, cand, 0, 0)
            got = []
            for voter in alive:
                rtt = rng.randrange(*LINK_MS) + rng.randrange(*LINK_MS)
                if rng.random() < loss:
                    continue
                state[voter], ok = consider_vote(
                    config, state[voter], req, local_voter=voter,
                    authenticated_sender=cand, local_log_term=0, local_log_index=0)
                if ok:
                    got.append((voter, req))
                    finish[cand] = max(finish.get(cand, 0), start + rtt)
            grants[cand] = got
        for cand, got in grants.items():
            if election_majority(config, VoteRequest(ROOM, 1, term, cand, 0, 0), got):
                winners.setdefault(term, []).append(cand)
        if winners.get(term):
            return max(finish[w] for w in winners[term]), winners
        now = max(finish.values(), default=first) + 1
    return None, winners


@pytest.mark.parametrize("count", [3, 5, 20])
def test_recovery_is_safe_and_p95_is_bounded(count):
    samples = []
    for seed in range(200):
        elapsed, winners = recover(count, seed)
        assert all(len(w) == 1 for w in winners.values()), (count, seed, winners)
        assert elapsed is not None, (count, seed)
        samples.append(elapsed)
    p95 = percentile(samples, 95)
    # One timeout window plus election RTT, with room for a few split retries.
    assert percentile(samples, 50) < 2 * TIMEOUT_MS + 200
    assert p95 < 4 * TIMEOUT_MS, (count, p95)


def test_recovery_is_deterministic_per_seed():
    assert recover(5, 7) == recover(5, 7)


def test_two_survivors_of_five_never_elect():
    """Majority loss: with 3 of 5 voters dead nothing can win (needs fencing)."""
    config = VoterConfig(ROOM, 1, frozenset(f"{i:032x}" for i in range(1, 6)))
    survivors = [f"{i:032x}" for i in (4, 5)]
    req = VoteRequest(ROOM, 1, 1, survivors[0], 0, 0)
    grants = [(v, req) for v in survivors]
    assert not election_majority(config, req, grants)


def test_the_p95_assertion_can_fail():
    samples = [100.0] * 90 + [10_000.0] * 10
    assert percentile(samples, 95) > 4 * TIMEOUT_MS
