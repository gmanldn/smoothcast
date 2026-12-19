"""Bounded exhaustive model of room authority, commit ACKs and receiver fencing (#1246).

A breadth-first explicit-state checker, test-only and never imported by the
application. It explores *every* interleaving of a small abstract protocol and
checks safety invariants in each reachable state. Decisions that production
already implements are delegated to the production validators, so the model
checks them rather than a copy:

* votes            -> ``mesh_roles.consider_vote``
* winning a term   -> ``mesh_roles.election_majority``
* executor fencing -> ``mesh_authority.check_admission``

Log replication and commit counting have no production implementation yet
(#1229/#1231 follow-ups); here they are an abstract reference the eventual
implementation must refine, not a second protocol to ship.

Abstractions (what the bound does and does not cover)
-----------------------------------------------------
* The network never forgets a sent message. Any message may be delivered to
  any recipient at any time, any number of times, or never. That covers loss,
  duplication, reordering, delay and every partition/heal schedule (a
  partition is a period in which nothing crosses it).
* To keep the space small, a leader's append messages are stored as the
  longest log and commit index it has published in its term; a follower may
  receive any prefix of that log (an older or delayed message). Follower
  acknowledgements are stored as the longest match each follower has reported
  per term. Both are exact for a single leader per term, and a second leader
  in a term is itself reported as a violation.
* Crash and restart are one step: volatile state (role, commit index, the
  leader's dispatched set) is lost; term, vote and log survive. A node that is
  down for a while is a node that takes no step.
* Append messages carry the leader's whole (tiny) log. A follower keeps its own
  log when the message is a prefix of it, so a delayed short message can never
  truncate entries a later message added.
* One trusted executor owns the receiver. It holds a monotone term fence, sees
  the receiver's session generation, and writes a durable intent record before
  it sends. Acquiring the fence is atomic. The receiver cannot attest anything:
  an executor crash around the send leaves an intent whose physical effect is
  unknown, and such a command is never sent again.
* Fixed voter configuration; revisions, payload bytes, receiver firmware, time
  and leases are not modelled. Liveness is not checked. This is evidence over
  a bounded state space, not an unbounded proof, and it does not show physical
  exactly-once where a receiver cannot attest.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from itertools import permutations
from typing import Iterator, NamedTuple

from mesh_authority import CAPABILITY, AuthorityError, Fence, check_admission, parse_command
from mesh_roles import VoteRequest, VoteState, VoterConfig, consider_vote, election_majority
from peer_protocol import Agreement

FOLLOWER, CANDIDATE, LEADER = 0, 1, 2
ROOM = "a" * 32
SESSION = "c" * 32
_AGREEMENT = Agreement(1, frozenset({CAPABILITY}))

# Deliberate faults for negative controls. Each must yield a counterexample.
MUTATIONS = (
    "forget_vote",            # restart loses the durable vote
    "minority_commit",        # leader commits without a majority of acks
    "no_dedupe",              # leader admits an already-logged command ID again
    "dispatch_uncommitted",   # leader dispatches before the entry is committed
    "no_fence",               # executor ignores a stale term
    "no_generation_check",    # executor ignores a moved/foreign session
    "retry_uncertain",        # executor re-sends when only an intent is recorded
)


@dataclass(frozen=True)
class Bound:
    nodes: int = 3
    terms: int = 2
    commands: int = 2
    restarts: int = 1
    takeovers: int = 0
    executor_crashes: int = 0
    mutation: str | None = None

    def __post_init__(self) -> None:
        if self.mutation is not None and self.mutation not in MUTATIONS:
            raise ValueError("unknown mutation")
        if not 1 <= self.nodes <= 3 or self.terms < 1 or self.commands < 0:
            raise ValueError("bound outside the supported model")


class Result(NamedTuple):
    states: int
    transitions: int
    depth: int
    violation: str | None      # invariant name
    trace: tuple[str, ...]     # shortest action sequence reaching it
    complete: bool             # False when max_states stopped the search


def voter_id(index: int) -> str:
    return f"{index + 1:032x}"


@lru_cache(maxsize=None)
def _config(count: int) -> VoterConfig:
    return VoterConfig(ROOM, 1, frozenset(voter_id(i) for i in range(count)))


@lru_cache(maxsize=None)
def _request(count: int, term: int, candidate: int, log_term: int, log_index: int) -> VoteRequest:
    return VoteRequest(ROOM, 1, term, voter_id(candidate), log_term, log_index)


@lru_cache(maxsize=None)
def _vote(count: int, voter: int, term: int, voted: int, request: tuple[int, int, int, int],
          log_term: int, log_index: int) -> tuple[int, int, bool]:
    """Production vote rule on model integers: (new term, new vote, granted)."""
    config = _config(count)
    state = VoteState(ROOM, 1, term, None if voted < 0 else voter_id(voted))
    wire = _request(count, *request)
    new, granted = consider_vote(config, state, wire, local_voter=voter_id(voter),
                                 authenticated_sender=wire.candidate,
                                 local_log_term=log_term, local_log_index=log_index)
    new_vote = -1 if new.voted_for is None else int(new.voted_for, 16) - 1
    return new.term, new_vote, granted


@lru_cache(maxsize=None)
def _wins(count: int, request: tuple[int, int, int, int], grants: frozenset[int]) -> bool:
    wire = _request(count, *request)
    return election_majority(_config(count), wire, [(voter_id(v), wire) for v in grants])


@lru_cache(maxsize=None)
def _admission(term: int, command: str, generation: int, fence_term: int,
               fence_generation: int, replay: bool) -> str:
    """Production executor admission: 'new', 'replay' or the rejection code."""
    sender = voter_id(0)
    parsed = parse_command(dict(
        v=1, room_id=ROOM, sender_id=sender, command_id=command, term=term,
        config_epoch=1, expected_revision=0, target_id="cast:tv", session_id=SESSION,
        generation=generation, action="cast_now", payload={}))
    fence = Fence(ROOM, fence_term, 1, 0, "cast:tv", SESSION, fence_generation)
    try:
        return check_admission(parsed, fence, agreement=_AGREEMENT, authenticated_sender=sender,
                               prior_fingerprint=parsed.fingerprint if replay else None)
    except AuthorityError as exc:
        return str(exc)


def initial(bound: Bound):
    node = (0, -1, (), FOLLOWER, 0, frozenset())
    receiver = (0, 0, (), (), "")   # fence term, generation, records, effects, oracle fault
    budget = (bound.restarts, bound.takeovers, bound.executor_crashes)
    published = (None,) * bound.terms               # per term: (log, commit) sent by its leader
    acks = ((0,) * bound.nodes,) * bound.terms      # per term, per follower: longest match
    return (node,) * bound.nodes, frozenset(), published, acks, receiver, (), budget


def _tip(log) -> tuple[int, int]:
    return (log[-1][0], len(log)) if log else (0, 0)


def _put(nodes, index, node):
    return nodes[:index] + (node,) + nodes[index + 1:]


def successors(state, bound: Bound) -> Iterator[tuple[str, tuple]]:
    """Every enabled action as (label, next state). Deterministic order."""
    nodes, msgs, published, acks, receiver, ghost, budget = state
    count, mutation = bound.nodes, bound.mutation
    names = [f"c{i}" for i in range(bound.commands)]
    fence_term, generation, records, effects, fault = receiver

    for i, (term, voted, log, role, commit, sent) in enumerate(nodes):
        if role != LEADER and term < bound.terms:
            request = (term + 1, i, *_tip(log))
            new_term, new_vote, granted = _vote(count, i, term, voted, request, *_tip(log))
            if granted:
                yield (f"timeout n{i} t{new_term}",
                       (_put(nodes, i, (new_term, new_vote, log, CANDIDATE, commit, frozenset())),
                        msgs | {("rv", *request), ("vote", new_term, i, i)},
                        published, acks, receiver, ghost, budget))
        if role == CANDIDATE:
            request = (term, i, *_tip(log))
            grants = frozenset(m[2] for m in msgs if m[0] == "vote" and m[1] == term and m[3] == i)
            if _wins(count, request, grants):
                yield (f"lead n{i} t{term}",
                       (_put(nodes, i, (term, voted, log, LEADER, commit, frozenset())),
                        msgs, _put(published, term - 1, (log, commit)), acks,
                        receiver, ghost, budget))
        if role == LEADER:
            logged = {entry[1] for entry in log}
            if len(log) < bound.commands:
                for name in names:
                    if name in logged and mutation != "no_dedupe":
                        continue
                    grown = log + ((term, name, generation),)
                    yield (f"append n{i} {name}",
                           (_put(nodes, i, (term, voted, grown, role, commit, sent)),
                            msgs, _put(published, term - 1, (grown, commit)), acks,
                            receiver, ghost, budget))
            need = 1 if mutation == "minority_commit" else count // 2 + 1
            for k in range(len(log), commit, -1):
                if log[k - 1][0] != term:
                    break   # only a current-term entry may be committed by counting
                matched = sum(1 for j, match in enumerate(acks[term - 1]) if j != i and match >= k)
                if matched + 1 >= need:
                    prefix = log[:k]
                    extended = prefix if (len(prefix) > len(ghost)
                                          and prefix[:len(ghost)] == ghost) else ghost
                    yield (f"commit n{i} index{k}",
                           (_put(nodes, i, (term, voted, log, role, k, sent)),
                            msgs, _put(published, term - 1, (log, k)), acks,
                            receiver, extended, budget))
            limit = len(log) if mutation == "dispatch_uncommitted" else commit
            for k in range(limit):
                name, bound_generation = log[k][1], log[k][2]
                if name not in sent:
                    yield (f"dispatch n{i} {name}",
                           (_put(nodes, i, (term, voted, log, role, commit, sent | {name})),
                            msgs | {("dsp", term, name, bound_generation)},
                            published, acks, receiver, ghost, budget))
            if term > fence_term:
                yield (f"acquire-fence n{i} t{term}",
                       (nodes, msgs, published, acks,
                        (term, generation, records, effects, fault), ghost, budget))
        if budget[0] and (role != FOLLOWER or commit or sent
                          or (mutation == "forget_vote" and voted >= 0)):
            kept = -1 if mutation == "forget_vote" else voted
            yield (f"restart n{i}",
                   (_put(nodes, i, (term, kept, log, FOLLOWER, 0, frozenset())),
                    msgs, published, acks, receiver, ghost,
                    (budget[0] - 1, budget[1], budget[2])))

    for index, sent_by_leader in enumerate(published):
        if sent_by_leader is None:
            continue
        m_term, (full_log, full_commit) = index + 1, sent_by_leader
        for j, (term, voted, log, role, commit, sent) in enumerate(nodes):
            if m_term < term or (role == LEADER and m_term == term):
                continue
            for length in range(len(full_log) + 1):
                m_log = full_log[:length]
                kept_log = log if log[:length] == m_log else m_log
                row = acks[index]
                following = (
                    _put(nodes, j, (m_term, voted if m_term == term else -1, kept_log, FOLLOWER,
                                    max(commit, min(full_commit, length)), frozenset())),
                    msgs, published, _put(acks, index, _put(row, j, max(row[j], length))),
                    receiver, ghost, budget)
                if following != state:
                    yield f"deliver-append n{j} t{m_term} len{length}", following

    for message in sorted(msgs, key=repr):
        kind = message[0]
        if kind == "rv":
            _, m_term, candidate, log_term, log_index = message
            for j, (term, voted, log, role, commit, sent) in enumerate(nodes):
                if j == candidate:
                    continue
                new_term, new_vote, granted = _vote(
                    count, j, term, voted, (m_term, candidate, log_term, log_index), *_tip(log))
                if (new_term, new_vote) == (term, voted) and not granted:
                    continue
                stepped = (FOLLOWER, frozenset()) if new_term > term else (role, sent)
                reply = msgs | {("vote", m_term, j, candidate)} if granted else msgs
                following = (_put(nodes, j, (new_term, new_vote, log, stepped[0], commit, stepped[1])),
                             reply, published, acks, receiver, ghost, budget)
                if following != state:
                    yield f"deliver-vote-request n{j} from n{candidate} t{m_term}", following
        elif kind == "dsp":
            _, m_term, name, m_generation = message
            prior = dict(records).get(name)
            replay = prior is not None and not (mutation == "retry_uncertain" and prior == "intent")
            verdict = _admission(m_term, name, m_generation, fence_term, generation, replay)
            if verdict == "stale_authority" and mutation == "no_fence":
                verdict = _admission(m_term, name, m_generation, m_term, generation, replay)
            if verdict == "stale_target" and mutation == "no_generation_check":
                verdict = _admission(m_term, name, generation, max(fence_term, m_term)
                                     if mutation == "no_fence" else fence_term, generation, replay)
            if verdict != "new":
                continue   # rejected or replayed: no send, executor state unchanged
            # Independent oracle: what a correct executor must never let through.
            wrong = ("stale term" if m_term < fence_term else
                     "foreign session" if m_generation != generation else "")
            others = tuple(r for r in records if r[0] != name)
            done = tuple(sorted(others + ((name, "done"),)))
            intent = tuple(sorted(others + ((name, "intent"),)))
            landed = effects + (name,)
            label = f"execute {name} t{m_term}"
            yield label, (nodes, msgs, published, acks,
                          (fence_term, generation, done, landed, fault or wrong), ghost, budget)
            if budget[2]:
                spent = (budget[0], budget[1], budget[2] - 1)
                yield (label + " then executor crash before receipt",
                       (nodes, msgs, published, acks,
                        (fence_term, generation, intent, landed, fault or wrong), ghost, spent))
                yield (f"executor crash before sending {name}",
                       (nodes, msgs, published, acks,
                        (fence_term, generation, intent, effects, fault), ghost, spent))

    if budget[1]:
        yield ("foreign takeover of receiver",
               (nodes, msgs, published, acks,
                (fence_term, generation + 1, records, effects, fault), ghost,
                (budget[0], budget[1] - 1, budget[2])))


def violation(state, bound: Bound) -> str | None:
    """Name of the first safety invariant this state breaks, if any."""
    nodes, _msgs, _published, _acks, receiver, ghost, _budget = state
    leaders = [node[0] for node in nodes if node[3] == LEADER]
    if len(leaders) != len(set(leaders)):
        return "one_authority_per_term"
    for term, _voted, log, role, commit, _sent in nodes:
        prefix = log[:commit]
        if prefix != ghost[:len(prefix)]:
            return "committed_prefixes_agree"
        if role == LEADER:
            for index, entry in enumerate(ghost):
                if entry[0] < term and log[index:index + 1] != (entry,):
                    return "acknowledged_command_survives"
    for index, entry in enumerate(ghost):
        holders = sum(1 for node in nodes if node[2][index:index + 1] == (entry,))
        if holders <= len(nodes) // 2:
            return "minority_cannot_commit"
    committed = [entry[1] for entry in ghost]
    if len(committed) != len(set(committed)):
        return "command_id_committed_once"
    effects = receiver[3]
    if len(effects) != len(set(effects)):
        return "no_duplicate_physical_effect"
    if any(name not in committed for name in effects):
        return "only_committed_commands_execute"
    if receiver[4]:
        return "stale_authority_cannot_execute"
    return None


def canonical(state):
    """One representative of the states that differ only by renaming nodes.

    Sound because no rule depends on a node's index: each representative is a
    real reachable state up to renaming, and the invariants are symmetric.
    """
    nodes, msgs, published, acks, receiver, ghost, budget = state
    count = len(nodes)
    if count == 1:
        return state
    best = best_key = None
    for order in permutations(range(count)):      # order[old index] = new index
        moved = [None] * count
        for old, (term, voted, log, role, commit, sent) in enumerate(nodes):
            moved[order[old]] = (term, voted if voted < 0 else order[voted], log, role, commit,
                                 tuple(sorted(sent)))
        renamed = sorted(
            (m[0], m[1], order[m[2]], *m[3:]) if m[0] == "rv" else
            (m[0], m[1], order[m[2]], order[m[3]]) if m[0] == "vote" else m
            for m in msgs)
        rows = []
        for row in acks:
            new_row = [0] * count
            for old, match in enumerate(row):
                new_row[order[old]] = match
            rows.append(tuple(new_row))
        key = (tuple(moved), tuple(renamed), tuple(rows))
        if best_key is None or key < best_key:
            best_key = key
            best = (tuple(node[:5] + (frozenset(node[5]),) for node in moved),
                    frozenset(renamed), published, tuple(rows), receiver, ghost, budget)
    return best


def explore(bound: Bound, *, max_states: int | None = None, symmetry: bool = False,
            compact: bool = False) -> Result:
    """Breadth-first search; the first violation found has a shortest trace.

    ``symmetry`` explores one representative per node renaming. ``compact``
    remembers visited states by 64-bit hash only, trading the trace (and a
    negligible chance of a hash collision hiding a state) for memory.
    """
    start = canonical(initial(bound)) if symmetry else initial(bound)
    if compact:
        return _explore_compact(start, bound, max_states, symmetry)
    parents: dict = {start: None}
    frontier = deque([(start, 0)])
    transitions = depth = 0
    broken = violation(start, bound)
    found = start if broken else None
    while frontier and found is None:
        state, level = frontier.popleft()
        depth = max(depth, level)
        for label, following in successors(state, bound):
            transitions += 1
            if symmetry:
                following = canonical(following)
            if following in parents:
                continue
            parents[following] = (state, label)
            broken = violation(following, bound)
            if broken:
                found = following
                break
            frontier.append((following, level + 1))
        if max_states is not None and len(parents) >= max_states:
            return Result(len(parents), transitions, depth, None, (), False)
    trace: list[str] = []
    cursor = found
    while cursor is not None and parents[cursor] is not None:
        cursor, label = parents[cursor]
        trace.append(label)
    return Result(len(parents), transitions, depth, broken if found is not None else None,
                  tuple(reversed(trace)), True)


def _explore_compact(start, bound: Bound, max_states: int | None, symmetry: bool) -> Result:
    seen = {hash(start)}
    frontier = deque([(start, 0)])
    transitions = depth = 0
    broken = violation(start, bound)
    while frontier and not broken:
        state, level = frontier.popleft()
        depth = max(depth, level)
        for _label, following in successors(state, bound):
            transitions += 1
            if symmetry:
                following = canonical(following)
            mark = hash(following)
            if mark in seen:
                continue
            seen.add(mark)
            broken = violation(following, bound)
            if broken:
                break
            frontier.append((following, level + 1))
        if max_states is not None and len(seen) >= max_states:
            return Result(len(seen), transitions, depth, None, (), False)
    return Result(len(seen), transitions, depth, broken, (), True)


def replay(bound: Bound, trace: tuple[str, ...], *, symmetry: bool = False) -> str | None:
    """Re-run a saved trace by label; return the invariant broken at its end.

    A trace found with ``symmetry`` names nodes of each step's representative
    state, so it must be replayed with the same setting.
    """
    state = canonical(initial(bound)) if symmetry else initial(bound)
    for step in trace:
        choices = dict(successors(state, bound))
        if step not in choices:
            raise AssertionError(f"action not enabled: {step}")
        state = canonical(choices[step]) if symmetry else choices[step]
    return violation(state, bound)
