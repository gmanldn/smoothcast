"""Exhaustive small-state checks of authority, commit ACKs and receiver fencing (#1246).

Fast lane: four complete bounds, about 26,500 states, a few seconds.
Extended lane (opt-in, ``SMOOTHCAST_MESH_MODEL=extended``): larger complete
bounds plus a capped three-node, two-term, two-command search. The cap is a
memory limit: breadth-first order means every behaviour up to the reported
depth is covered, and nothing deeper is claimed.
Full lane (opt-in, ``SMOOTHCAST_MESH_MODEL=full``, about 20 minutes): the same
three-node, two-term, two-command bound exhausted with node-renaming symmetry
and hash-compact visited states: 818,705 states, 3,821,754 transitions, depth
24, no violation. That bound has no restart; restart with three nodes is
covered only with one term or without commands.

Each negative control removes one safeguard and must produce the pinned
shortest counterexample. See ``mesh_authority_model`` for the abstractions.
"""
from __future__ import annotations

import importlib
from itertools import combinations
import os

import pytest

import mesh_authority_model as model
from mesh_authority_model import Bound
from mesh_roles import (DurableVoter, VoteRequest, VoterConfig, VoterTransition,
                        transition_quorum)

EXTENDED = os.environ.get("SMOOTHCAST_MESH_MODEL") == "extended"

# (bound, exact reachable states). A changed count means the model or a
# production rule it calls changed: re-read the diff before updating a number.
FAST = [
    (Bound(nodes=1, takeovers=1, executor_crashes=1), 10732),
    (Bound(nodes=2, restarts=0), 6499),
    (Bound(nodes=3, commands=0), 8266),
    (Bound(nodes=3, terms=1, commands=1, restarts=0), 965),
]
SLOW = [
    (Bound(nodes=2), 55450),
    (Bound(nodes=3, commands=1, restarts=0), 87558),
    (Bound(nodes=3, terms=1), 92132),
]


def _ident(bound: Bound) -> str:
    return (f"n{bound.nodes}-t{bound.terms}-c{bound.commands}-r{bound.restarts}"
            f"-k{bound.takeovers}-x{bound.executor_crashes}")


def _assert_safe(bound: Bound, expected: int | None) -> None:
    result = model.explore(bound)
    assert result.complete
    assert result.violation is None, (result.violation, result.trace)
    assert result.states > 1 and result.transitions >= result.states - 1
    if expected is not None:
        assert result.states == expected


@pytest.mark.parametrize("bound,expected", FAST, ids=[_ident(b) for b, _ in FAST])
def test_every_reachable_state_keeps_the_safety_invariants(bound, expected):
    _assert_safe(bound, expected)


@pytest.mark.skipif(not EXTENDED, reason="opt-in: SMOOTHCAST_MESH_MODEL=extended")
@pytest.mark.parametrize("bound,expected", SLOW, ids=[_ident(b) for b, _ in SLOW])
def test_extended_bounds_keep_the_safety_invariants(bound, expected):
    _assert_safe(bound, expected)


@pytest.mark.skipif(not EXTENDED, reason="opt-in: SMOOTHCAST_MESH_MODEL=extended")
def test_three_nodes_two_terms_two_commands_to_a_memory_cap():
    result = model.explore(Bound(nodes=3, restarts=0), max_states=400_000)
    assert result.violation is None, (result.violation, result.trace)
    assert result.depth >= 12   # every behaviour of up to this many steps was checked


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_MESH_MODEL") != "full",
                    reason="opt-in, about 20 minutes: SMOOTHCAST_MESH_MODEL=full")
def test_three_nodes_two_terms_two_commands_exhausted_with_symmetry():
    result = model.explore(Bound(nodes=3, restarts=0), symmetry=True, compact=True)
    assert result.complete and result.violation is None
    assert (result.states, result.transitions, result.depth) == (818705, 3821754, 24)


def test_the_search_reaches_committed_and_executed_commands():
    """Guard against a vacuous pass: the interesting states must be reachable."""
    bound = Bound(nodes=2, restarts=0)
    trace = ("timeout n0 t1", "deliver-vote-request n1 from n0 t1", "lead n0 t1",
             "append n0 c0", "deliver-append n1 t1 len1", "commit n0 index1",
             "acquire-fence n0 t1", "dispatch n0 c0", "execute c0 t1",
             "timeout n1 t2", "deliver-vote-request n0 from n1 t2", "lead n1 t2",
             "append n1 c1", "deliver-append n0 t2 len2", "commit n1 index2")
    assert model.replay(bound, trace) is None
    state = model.initial(bound)
    for step in trace:
        state = dict(model.successors(state, bound))[step]
    nodes, _msgs, _published, _acks, receiver, ghost, _budget = state
    assert [entry[1] for entry in ghost] == ["c0", "c1"]
    assert receiver[3] == ("c0",)
    assert [node[3] for node in nodes] == [model.FOLLOWER, model.LEADER]


# Shortest counterexample per removed safeguard, found by the breadth-first
# search and kept as a replayable regression.
COUNTEREXAMPLES = {
    "forget_vote": (
        Bound(nodes=3, commands=0, mutation="forget_vote"), "one_authority_per_term",
        ("timeout n0 t1", "timeout n1 t1", "deliver-vote-request n2 from n0 t1", "lead n0 t1",
         "restart n2", "deliver-vote-request n2 from n1 t1", "lead n1 t1")),
    "minority_commit": (
        Bound(nodes=3, commands=1, restarts=0, mutation="minority_commit"),
        "minority_cannot_commit",
        ("timeout n0 t1", "deliver-vote-request n1 from n0 t1", "lead n0 t1", "append n0 c0",
         "commit n0 index1")),
    "no_dedupe": (
        Bound(nodes=2, terms=1, restarts=0, mutation="no_dedupe"), "command_id_committed_once",
        ("timeout n0 t1", "deliver-vote-request n1 from n0 t1", "lead n0 t1", "append n0 c0",
         "append n0 c0", "deliver-append n1 t1 len2", "commit n0 index2")),
    "dispatch_uncommitted": (
        Bound(nodes=1, terms=1, restarts=0, mutation="dispatch_uncommitted"),
        "only_committed_commands_execute",
        ("timeout n0 t1", "lead n0 t1", "append n0 c0", "dispatch n0 c0",
         "acquire-fence n0 t1", "execute c0 t1")),
    "no_fence": (
        Bound(nodes=2, commands=1, restarts=0, mutation="no_fence"),
        "stale_authority_cannot_execute",
        ("timeout n0 t1", "deliver-vote-request n1 from n0 t1", "lead n0 t1", "append n0 c0",
         "deliver-append n1 t1 len1", "commit n0 index1", "dispatch n0 c0", "timeout n1 t2",
         "deliver-vote-request n0 from n1 t2", "lead n1 t2", "acquire-fence n1 t2",
         "execute c0 t1")),
    "no_generation_check": (
        Bound(nodes=1, terms=1, commands=1, restarts=0, takeovers=1,
              mutation="no_generation_check"), "stale_authority_cannot_execute",
        ("timeout n0 t1", "lead n0 t1", "append n0 c0", "commit n0 index1", "dispatch n0 c0",
         "acquire-fence n0 t1", "foreign takeover of receiver", "execute c0 t1")),
    "retry_uncertain": (
        Bound(nodes=1, commands=1, executor_crashes=1, mutation="retry_uncertain"),
        "no_duplicate_physical_effect",
        ("timeout n0 t1", "lead n0 t1", "append n0 c0", "commit n0 index1", "dispatch n0 c0",
         "acquire-fence n0 t1", "execute c0 t1 then executor crash before receipt",
         "execute c0 t1")),
}


def test_every_mutation_has_a_negative_control():
    assert set(COUNTEREXAMPLES) == set(model.MUTATIONS)


@pytest.mark.parametrize("mutation", model.MUTATIONS)
def test_removing_a_safeguard_yields_the_shortest_counterexample(mutation):
    bound, invariant, trace = COUNTEREXAMPLES[mutation]
    result = model.explore(bound)
    assert result.violation == invariant
    assert len(result.trace) == len(trace)       # breadth-first: none shorter exists
    assert model.replay(bound, result.trace) == invariant
    assert model.replay(bound, trace) == invariant


@pytest.mark.parametrize("mutation", model.MUTATIONS)
def test_saved_counterexample_is_harmless_with_the_safeguard_in_place(mutation):
    """The same schedule against the unmutated rules must not break anything."""
    bound, _invariant, trace = COUNTEREXAMPLES[mutation]
    sound = Bound(**{**bound.__dict__, "mutation": None})
    state = model.initial(sound)
    for step in trace:
        choices = dict(model.successors(state, sound))
        if step not in choices:      # the safeguard refused this step
            break
        state = choices[step]
        assert model.violation(state, sound) is None
    else:
        pytest.fail("the unmutated model accepted the whole faulty schedule")


def test_vote_loss_counterexample_against_the_durable_voter(tmp_path):
    """The forget_vote trace, replayed on the production sqlite-backed voter.

    n2 grants n0 in term 1, the process restarts (a new adapter on the same
    file), then n1's request for the same term arrives. It must be refused.
    """
    voters = [model.voter_id(i) for i in range(3)]
    config = VoterConfig(model.ROOM, 1, frozenset(voters))
    path = tmp_path / "votes" / "n2.sqlite"
    DurableVoter(path, config, voters[2]).bootstrap()

    def ask(candidate):
        request = VoteRequest(model.ROOM, 1, 1, candidate, 0, 0)
        return DurableVoter(path, config, voters[2]).consider(   # fresh adapter = restart
            request, authenticated_sender=candidate, local_log_term=0, local_log_index=0)

    assert ask(voters[0])[1] is True
    state, granted = ask(voters[1])
    assert granted is False and state.voted_for == voters[0]
    assert ask(voters[0])[1] is True     # a duplicate of the granted request stays granted


def _majorities(voters):
    need = len(voters) // 2 + 1
    return [frozenset(c) for size in range(need, len(voters) + 1)
            for c in combinations(sorted(voters), size)]


def test_every_membership_transition_quorum_intersects_both_configurations():
    """Exhaustive over four nodes: 210 transitions, every acknowledgement set."""
    ids = [model.voter_id(i) for i in range(4)]
    subsets = [frozenset(c) for size in range(1, 5) for c in combinations(ids, size)]
    every_ack = [frozenset()] + subsets
    transitions = unsafe_if_new_only = 0
    for old in subsets:
        for new in subsets:
            if old == new:
                continue
            transitions += 1
            transition = VoterTransition(model.ROOM, 1, 2, old, new)
            for ack in every_ack:
                if transition_quorum(transition, ack):
                    assert all(ack & quorum for quorum in _majorities(old) + _majorities(new))
                # Negative control: counting the new configuration alone would
                # let a quorum form that an old-configuration majority never saw.
                elif (len(ack & new) > len(new) // 2
                        and any(not ack & quorum for quorum in _majorities(old))):
                    unsafe_if_new_only += 1
    assert transitions == 210
    assert unsafe_if_new_only > 0


# Model invariant -> production owner (module, attribute) or the ticket that
# still has to provide one. Checked so a rename cannot silently orphan a row.
INVARIANT_OWNERS = {
    "one_authority_per_term": [("mesh_roles", "consider_vote"), ("mesh_roles", "election_majority"),
                               ("mesh_roles", "DurableVoter")],
    "committed_prefixes_agree": [("room_journal", "RoomJournal"), "#1231 replicated log"],
    "acknowledged_command_survives": [("room_store", "RoomStore"), ("room_journal", "open_store"),
                                      "#1231 replicated log"],
    "minority_cannot_commit": [("mesh_roles", "transition_quorum"), "#1229 commit quorum"],
    "command_id_committed_once": [("room_store", "RoomStore"), ("mesh_authority", "check_admission")],
    "no_duplicate_physical_effect": [("mesh_authority", "check_admission"),
                                     "#1233 executor intent record"],
    "only_committed_commands_execute": [("mesh_authority", "parse_receipt"),
                                        "#1233 dispatch after commit"],
    "stale_authority_cannot_execute": [("mesh_authority", "check_admission"),
                                       ("mesh_authority", "Fence")],
}


def test_every_invariant_names_its_production_owner():
    reported = {expected for _bound, expected, _trace in COUNTEREXAMPLES.values()}
    assert reported <= set(INVARIANT_OWNERS)
    for invariant, owners in INVARIANT_OWNERS.items():
        assert any(isinstance(owner, tuple) for owner in owners), invariant
        for owner in owners:
            if isinstance(owner, tuple):
                assert hasattr(importlib.import_module(owner[0]), owner[1]), owner


# Node-renaming symmetry (second slice): one representative per renaming.
@pytest.mark.parametrize("bound,full,reduced", [
    (Bound(nodes=2, restarts=0), 6499, 3251),
    (Bound(nodes=3, commands=0), 8266, 1416),
], ids=["n2", "n3-elections"])
def test_symmetry_reduction_keeps_the_verdict_with_fewer_states(bound, full, reduced):
    plain = model.explore(bound)
    folded = model.explore(bound, symmetry=True)
    compact = model.explore(bound, symmetry=True, compact=True)
    assert (plain.states, folded.states, compact.states) == (full, reduced, reduced)
    assert plain.violation is folded.violation is compact.violation is None
    assert folded.complete and compact.complete and folded.depth == plain.depth


def test_canonical_form_is_the_same_for_every_renaming_of_a_state():
    bound = Bound(nodes=3, commands=1, restarts=0)
    left = right = model.initial(bound)
    for step in ("timeout n0 t1", "deliver-vote-request n1 from n0 t1", "lead n0 t1",
                 "append n0 c0", "deliver-append n2 t1 len1"):
        left = dict(model.successors(left, bound))[step]
    for step in ("timeout n2 t1", "deliver-vote-request n0 from n2 t1", "lead n2 t1",
                 "append n2 c0", "deliver-append n1 t1 len1"):
        right = dict(model.successors(right, bound))[step]
    assert left != right
    assert model.canonical(left) == model.canonical(right)
    assert model.canonical(model.canonical(left)) == model.canonical(left)


@pytest.mark.parametrize("mutation", model.MUTATIONS)
def test_symmetry_reduction_still_finds_every_counterexample(mutation):
    bound, invariant, trace = COUNTEREXAMPLES[mutation]
    folded = model.explore(bound, symmetry=True)
    assert folded.violation == invariant
    assert len(folded.trace) == len(trace)
    assert model.replay(bound, folded.trace, symmetry=True) == invariant
    assert model.explore(bound, symmetry=True, compact=True).violation == invariant
