"""Primary media node succession (#399)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_roles as roles
import mesh_sim as ms
from mesh_full_node import FullNode

C = roles.Candidate


def test_pure_choice_is_minimum_epoch_then_id_and_ignores_input_order():
    nodes = [C("b" * 32, 10, 99), C("a" * 32, 10, 99), C("c" * 32, 5, 99)]
    assert roles.choose_primary(nodes, None) == "c" * 32
    assert roles.choose_primary(reversed(nodes), None) == "c" * 32
    tie = [C("b" * 32, 7, 99), C("a" * 32, 7, 99)]
    assert roles.choose_primary(tie, None) == "a" * 32
    assert roles.choose_primary([], None) is None
    assert roles.choose_primary([C("x" * 32, 1, 0)], None) == "x" * 32


def test_hysteresis_blocks_a_fresh_older_node_until_it_has_been_alive_long_enough():
    me, old = C("b" * 32, 10, 99), C("a" * 32, 1, 2.0)
    assert roles.choose_primary([me, old], "b" * 32, 5.0) == "b" * 32
    old = C("a" * 32, 1, 5.0)
    assert roles.choose_primary([me, old], "b" * 32, 5.0) == "a" * 32     # older wins on merge


def test_a_suspect_primary_keeps_the_role_but_a_suspect_never_gains_it():
    cur = C("b" * 32, 5, 99, suspect=True)
    other = C("c" * 32, 9, 99)
    assert roles.choose_primary([cur, other], "b" * 32) == "b" * 32
    assert roles.choose_primary([cur, other], None) == "c" * 32
    assert roles.choose_primary([cur], None) == "b" * 32


def test_when_nobody_is_eligible_yet_the_oldest_still_leads():
    nodes = [C("b" * 32, 9, 1.0), C("a" * 32, 9, 0.5)]
    assert roles.choose_primary(nodes, None, 5.0) == "a" * 32


class PrimaryNode(FullNode):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.changed = []
        self.skew = kw["clock"].wall() - kw["clock"].monotonic()
        self.tracker = roles.PrimaryTracker(
            clock=kw["clock"], own_id=kw["node_id"], own_epoch=kw["boot_epoch"],
            members=lambda: [(m.node_id, m.boot_id, m.boot_epoch, m.status == "suspect")
                             for m in self.membership.members()],
            on_change=self.changed.append)

    def start(self):
        super().start()
        self.tracker.start()

    def stop(self, clean):
        self.tracker.close()
        super().stop(clean)


def primaries(w):
    return {h.node.tracker.primary for h in w.running()}


def world(seed=1, **kw):
    return ms.SimWorld(seed, PrimaryNode, **kw)


def test_the_first_node_up_is_primary_and_everyone_agrees():
    w = world(1)
    first = w.add()
    w.run(1)
    assert first.node.tracker.is_primary and first.node.changed[0].reason == "first"
    w.run(10)
    for _ in range(5):
        w.add()
        w.run(2)
    w.run(10)
    assert primaries(w) == {first.node_id}
    assert sum(h.node.tracker.is_primary for h in w.running()) == 1


def test_handover_when_the_primary_crashes_or_leaves_is_fast_and_silent():
    for clean, budget in ((False, 8.0), (True, 6.0)):
        w = world(2)
        nodes = w.join(5)
        w.run(15)
        lead = next(h for h in nodes if h.node.tracker.is_primary)
        expected = min((h for h in nodes if h is not lead),
                       key=lambda h: (h.node.local.boot_epoch, h.node_id)).node_id
        elapsed = w.measure_leave(lead, clean=clean)
        got = w.run_until(lambda: primaries(w) == {expected}, budget)
        assert got is not None and elapsed + got < budget + 1
        assert w.converged()


def test_losing_the_primary_changes_nothing_but_the_label():
    w = world(3)
    nodes = w.join(4)
    w.run(15)
    other = next(h for h in nodes if not h.node.tracker.is_primary)
    w.add_target(other, "mine")
    lead = next(h for h in nodes if h.node.tracker.is_primary)
    w.crash(lead)
    w.run(12)
    assert "mine" in other.node.target_ids() and w.converged()


def test_two_meshes_merging_adopt_the_older_primary():
    w = world(4)
    a = w.join(3)
    w.run(2)
    w.partition(a[:1], a[1:])
    w.run(20)
    assert len(primaries(w)) == 2
    w.heal()
    assert w.run_until(lambda: len(primaries(w)) == 1, 15.0) is not None
    assert primaries(w) == {min(a, key=lambda h: (h.node.local.boot_epoch, h.node_id)).node_id}


def test_no_flapping_under_heavy_packet_loss():
    w = world(5)
    w.join(6)
    w.run(15)
    w.set_loss(0.2)
    before = sum(h.node.tracker.changes for h in w.running())
    w.run(1800)
    assert sum(h.node.tracker.changes for h in w.running()) - before == 0


@pytest.mark.parametrize("skew_days", [-1, 1])
def test_clock_skew_changes_who_is_first_but_never_agreement(skew_days):
    w = world(6)
    handles = []
    for index in range(5):
        h = w.add(start=False, skew_s=skew_days * 86400 * (index % 2))
        handles.append(h)
    for h in handles:
        w.start(h)
        w.run(1)
    w.run(20)
    assert len(primaries(w)) == 1 and w.converged()


def test_agreement_holds_across_seeded_random_churn_for_60_seeds():
    for seed in range(60):
        w = world(seed)
        ms.random_scenario(w)
        assert w.converged(), seed
        w.run(8)
        live = {h.node_id for h in w.running()}
        assert len(primaries(w)) == 1 and primaries(w) <= live, (seed, primaries(w))


# Fixed-config authoritative vote foundation. The old discovery tracker tests
# above remain unchanged; a discovered primary is not an elected authority.
@pytest.mark.parametrize("room_id,voters", [
    ("room", frozenset({"1" * 32})),
    ("A" * 32, frozenset({"1" * 32})),
    ("a" * 32, frozenset({"1" * 31})),
    ("a" * 32, frozenset({"G" + "0" * 31})),
])
def test_voter_configuration_requires_stable_lowercase_128_bit_ids(room_id, voters):
    with pytest.raises(ValueError, match="invalid voter configuration"):
        roles.VoterConfig(room_id, 1, voters)


def _vote_fixture(count=3):
    voters = frozenset(f"{i:032x}" for i in range(1, count + 1))
    config = roles.VoterConfig("a" * 32, 1, voters)
    candidate = min(voters)
    request = roles.VoteRequest(config.room_id, config.epoch, 2, candidate, 1, 5)
    state = roles.VoteState(config.room_id, config.epoch, 1)
    return config, state, request


def _consider(config, state, request, **kwargs):
    return roles.consider_vote(config, state, request, **(
        dict(local_voter=min(config.voters), authenticated_sender=request.candidate,
             local_log_term=1, local_log_index=5) | kwargs))


def test_vote_is_idempotent_and_persisted_state_blocks_second_candidate():
    from dataclasses import replace

    config, state, request = _vote_fixture()
    persisted, grant = _consider(config, state, request)
    assert grant and persisted.term == 2 and persisted.voted_for == request.candidate
    assert _consider(config, persisted, request) == (persisted, True)
    competing = replace(request, candidate=max(config.voters))
    assert _consider(config, persisted, competing) == (persisted, False)
    newer = replace(competing, term=3)
    updated, grant = _consider(config, persisted, newer)
    assert grant and updated.term == 3 and updated.voted_for == competing.candidate
    assert _consider(config, updated, request) == (updated, False)


def test_stale_log_cannot_win_even_at_higher_term():
    from dataclasses import replace

    config, state, request = _vote_fixture()
    for stale in (replace(request, last_log_term=0, last_log_index=100),
                  replace(request, last_log_index=4)):
        updated, grant = _consider(config, state, stale)
        assert not grant and updated.term == 2 and updated.voted_for is None


def test_wrong_room_epoch_sender_and_nonvoter_never_get_vote():
    from dataclasses import replace

    config, state, request = _vote_fixture()
    for bad in (replace(request, room_id="b" * 32),
                replace(request, config_epoch=2),
                replace(request, term=True),
                replace(request, candidate="f" * 32)):
        assert _consider(config, state, bad) == (state, False)
    assert _consider(config, state, request, authenticated_sender="f" * 32) == (state, False)
    assert _consider(config, state, request, local_voter="f" * 32) == (state, False)
    with pytest.raises(ValueError):
        _consider(config, replace(state, config_epoch=2), request)


@pytest.mark.parametrize("count", [1, 2, 3, 5, 20])
def test_majority_uses_committed_voters_not_discovery_or_duplicate_grants(count):
    from dataclasses import replace

    config, _, request = _vote_fixture(count)
    voters = sorted(config.voters)
    majority = count // 2 + 1
    grants = [(v, request) for v in voters[:majority]]
    assert roles.election_majority(config, request, grants)
    minority = grants[:-1]
    invalid = [("f" * 32, request),
               (voters[-1], replace(request, term=1)),
               (voters[-1], replace(request, config_epoch=2))]
    assert not roles.election_majority(config, request, minority * 5 + invalid)


@pytest.mark.parametrize("count", [1, 2, 3, 5])
def test_two_candidates_cannot_both_collect_majority_in_one_term(count):
    from dataclasses import replace
    from itertools import product

    config, state, first = _vote_fixture(count)
    second = replace(first, candidate=max(config.voters))
    if first == second:
        return  # singleton cannot have a competing voter
    voters = sorted(config.voters)
    for order in product((False, True), repeat=count):
        grants = {first: [], second: []}
        for voter, reverse in zip(voters, order):
            persisted = state
            for request in ((second, first) if reverse else (first, second)):
                persisted, grant = _consider(config, persisted, request, local_voter=voter)
                if grant:
                    grants[request].append((voter, request))
        assert sum(roles.election_majority(config, request, votes)
                   for request, votes in grants.items()) <= 1


def test_malformed_grant_entries_are_ignored_not_fatal_or_counted():
    from dataclasses import replace

    config, _, request = _vote_fixture(3)
    first, second, third = sorted(config.voters)
    junk = [None, (), (second,), (second, request, 1), [], ([], request),
            ({}, request), (second, object()), (second, "x"),
            (second, replace(request, config_epoch=1.0)),
            (second, replace(request, term=True)), 7]
    # Junk neither raises nor adds a vote; one real grant is still a minority.
    assert not roles.election_majority(config, request, junk + [(first, request)])
    # Junk does not poison genuine grants that follow it.
    assert roles.election_majority(
        config, request, junk + [(first, request), (second, request)])


def test_vote_database_opens_with_interactive_busy_budget(tmp_path):
    import sqlite3
    from sqlite_busy import BUDGET_INTERACTIVE_S
    path = tmp_path / "votes.db"
    sqlite3.connect(path).close()
    store = roles.DurableVoter.__new__(roles.DurableVoter)
    store.path = path
    db = store._connect()
    try:
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == int(BUDGET_INTERACTIVE_S * 1000)
    finally:
        db.close()
