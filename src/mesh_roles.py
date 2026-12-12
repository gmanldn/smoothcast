"""Primary media node: deterministic "first node up" succession (ticket #399, "M6").

Every node computes the primary from the same membership view, so no election
messages exist to lose. The primary owns **nothing**: it only provides defaults
(which room a guest who opens the mesh entry address lands in, the mesh name,
advisory tie-breaks). Losing it never blocks another node's rooms, queues or
receivers.

Rule: among eligible live nodes pick the minimum ``(boot_epoch, node_id)``.
Only the *order* of announced values matters, so clock skew between machines
changes which node is first, never whether nodes agree. Hysteresis: a node must
be continuously alive for ``hysteresis_s`` before it can become, or displace,
the primary, so a flapping node cannot make the role bounce. A primary that is
only ``suspect`` keeps the role until it is declared dead. GTK-free.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat

from mesh_ports import Clock, TimerHandle
from sqlite_busy import connect_bounded


@dataclass(frozen=True)
class Candidate:
    node_id: str
    boot_epoch: int
    alive_for_s: float            # continuous time alive in *our* view
    suspect: bool = False


@dataclass(frozen=True)
class PrimaryChanged:
    old: str | None
    new: str | None
    reason: str                   # "first" | "lost" | "older-node" | "none"


def choose_primary(candidates: Iterable[Candidate], current: str | None,
                   hysteresis_s: float = 5.0) -> str | None:
    """Pure decision. Deterministic for equal inputs."""
    nodes = list(candidates)
    if not nodes:
        return None
    by_id = {c.node_id: c for c in nodes}
    eligible = [c for c in nodes
                if c.alive_for_s >= hysteresis_s or c.node_id == current
                or len(nodes) == 1]
    # Suspects may keep the role but never gain it.
    eligible = [c for c in eligible if not c.suspect or c.node_id == current]
    if not eligible:
        eligible = [c for c in nodes if not c.suspect] or nodes
    best = min(eligible, key=lambda c: (c.boot_epoch, c.node_id))
    if current in by_id and current is not None:
        incumbent = by_id[current]
        if (incumbent.boot_epoch, incumbent.node_id) <= (best.boot_epoch, best.node_id):
            return current
    return best.node_id


class PrimaryTracker:
    """Keeps the primary up to date from a membership snapshot function."""

    def __init__(self, *, clock: Clock, own_id: str, own_epoch: int,
                 members: Callable[[], Iterable[tuple[str, str, int, bool]]],
                 on_change: Callable[[PrimaryChanged], None],
                 hysteresis_s: float = 5.0, tick_s: float = 0.5,
                 hint: str | None = None) -> None:
        """*members* yields ``(node_id, boot_id, boot_epoch, suspect)`` for peers."""
        self._clock = clock
        self._own = own_id
        self._own_epoch = own_epoch
        self._members = members
        self._on_change = on_change
        self.hysteresis_s = hysteresis_s
        self._tick = tick_s
        self._since: dict[tuple[str, str], float] = {}
        self._born = clock.monotonic()
        self.primary: str | None = None
        self.hint = hint                  # last primary remembered by the cache (#401)
        self.changes = 0
        self._timer: TimerHandle | None = None
        self._closed = False

    def start(self) -> None:
        self.evaluate()
        self._timer = self._clock.call_later(self._tick, self._loop)

    def close(self) -> None:
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()

    def _loop(self) -> None:
        if self._closed:
            return
        self.evaluate()
        self._timer = self._clock.call_later(self._tick, self._loop)

    def evaluate(self) -> str | None:
        now = self._clock.monotonic()
        peers = list(self._members())
        live = {(n, b) for n, b, _e, _s in peers}
        for key in list(self._since):
            if key not in live:
                del self._since[key]
        candidates = [Candidate(self._own, self._own_epoch, now - self._born)]
        for node_id, boot_id, epoch, suspect in peers:
            since = self._since.setdefault((node_id, boot_id), now)
            candidates.append(Candidate(node_id, epoch, now - since, suspect))
        chosen = choose_primary(candidates, self.primary, self.hysteresis_s)
        if chosen != self.primary:
            old, self.primary = self.primary, chosen
            self.changes += 1
            reason = ("first" if old is None else "none" if chosen is None else
                      "lost" if old not in {c.node_id for c in candidates} else "older-node")
            try:
                self._on_change(PrimaryChanged(old, chosen, reason))
            except Exception:  # noqa: BLE001 - a bad change listener must not stop election
                pass
        return chosen

    @property
    def is_primary(self) -> bool:
        return self.primary == self._own




# Authoritative election foundation (#1229). The existing PrimaryTracker
# above is advisory only and must never be used to grant write authority.
@dataclass(frozen=True)
class VoterConfig:
    """One already-committed configuration; discovery cannot change it."""

    room_id: str
    epoch: int
    voters: frozenset[str]

    def __post_init__(self) -> None:
        if (not _valid_room_id(self.room_id)
                or type(self.epoch) is not int or not 1 <= self.epoch <= 2**53 - 1
                or not isinstance(self.voters, frozenset) or not self.voters
                or len(self.voters) > 64
                or any(not _valid_room_id(voter) for voter in self.voters)):
            raise ValueError("invalid voter configuration")


def _valid_room_id(value: object) -> bool:
    """Match the stable 128-bit, lowercase hex identity used on the wire."""
    return (type(value) is str and len(value) == 32
            and all(char in "0123456789abcdef" for char in value))


@dataclass(frozen=True)
class VoteState:
    """Persistent state of one voter in one room/configuration."""

    room_id: str
    config_epoch: int
    term: int = 0
    voted_for: str | None = None


@dataclass(frozen=True)
class VoteRequest:
    room_id: str
    config_epoch: int
    term: int
    candidate: str
    last_log_term: int
    last_log_index: int


def consider_vote(config: VoterConfig, state: VoteState, request: VoteRequest, *,
                  local_voter: str, authenticated_sender: str,
                  local_log_term: int, local_log_index: int) -> tuple[VoteState, bool]:
    """Propose a vote-state transition, not an externally visible vote.

    Caller must serialize transitions, validate wire messages/eligibility and
    persist the returned state before returning any grant. A failed durable
    write must never produce a grant. This fixed-config slice does not confer
    a leader lease, activate authority or implement reconfiguration.
    """
    if (type(state.config_epoch) is not int
            or (state.room_id, state.config_epoch) != (config.room_id, config.epoch)
            or (state.voted_for is not None and state.voted_for not in config.voters)):
        raise ValueError("vote state belongs to another configuration")
    counters = (state.term, request.term, request.config_epoch,
                request.last_log_term, request.last_log_index,
                local_log_term, local_log_index)
    if (any(type(n) is not int or not 0 <= n <= 2**53 - 1 for n in counters)
            or request.term == 0 or request.last_log_term > request.term
            or local_log_term > state.term):
        return state, False
    if (local_voter not in config.voters
            or not isinstance(request.candidate, str)
            or request.candidate != authenticated_sender
            or request.candidate not in config.voters
            or (request.room_id, request.config_epoch) != (config.room_id, config.epoch)
            or request.term < state.term):
        return state, False
    if request.term > state.term:
        state = VoteState(config.room_id, config.epoch, request.term)
    if ((request.last_log_term, request.last_log_index) <
            (local_log_term, local_log_index)):
        return state, False
    if state.voted_for not in (None, request.candidate):
        return state, False
    return VoteState(config.room_id, config.epoch, state.term, request.candidate), True


def election_majority(config: VoterConfig, request: VoteRequest,
                      persisted_grants: Iterable[tuple[str, VoteRequest]]) -> bool:
    """Count distinct authenticated grants bound to this exact election.

    The caller supplies grants only after remote durable-vote acknowledgement.
    Election majority is not proof of a current commit quorum or receiver lease.
    """
    if ((request.room_id, request.config_epoch) != (config.room_id, config.epoch)
            or any(type(n) is not int or not 0 <= n <= 2**53 - 1 for n in (
                request.config_epoch, request.term, request.last_log_term, request.last_log_index))
            or request.term < 1 or request.last_log_term > request.term
            or not isinstance(request.candidate, str) or request.candidate not in config.voters):
        return False
    voters: set[str] = set()
    for entry in persisted_grants:
        # A malformed entry is evidence of nothing: ignore it (never counted)
        # rather than letting it abort the election tally.
        if type(entry) is not tuple or len(entry) != 2:
            continue
        voter, granted = entry
        if (isinstance(voter, str) and voter in config.voters
                and type(granted) is VoteRequest and granted == request
                and all(type(n) is int for n in (
                    granted.config_epoch, granted.term,
                    granted.last_log_term, granted.last_log_index))):
            voters.add(voter)
    return len(voters) > len(config.voters) // 2



@dataclass(frozen=True)
class VoterTransition:
    """A proposed joint-consensus transition between committed voter sets."""

    room_id: str
    old_epoch: int
    new_epoch: int
    old_voters: frozenset[str]
    new_voters: frozenset[str]

    def __post_init__(self) -> None:
        if (not _valid_room_id(self.room_id)
                or type(self.old_epoch) is not int
                or not 1 <= self.old_epoch < 2**53 - 1
                or type(self.new_epoch) is not int
                or self.new_epoch != self.old_epoch + 1
                or not isinstance(self.old_voters, frozenset)
                or not self.old_voters or len(self.old_voters) > 64
                or any(not _valid_room_id(voter) for voter in self.old_voters)
                or not isinstance(self.new_voters, frozenset)
                or not self.new_voters or len(self.new_voters) > 64
                or any(not _valid_room_id(voter) for voter in self.new_voters)
                or self.old_voters == self.new_voters):
            raise ValueError("invalid voter transition")


def begin_transition(committed: VoterConfig, *, new_voters: frozenset[str],
                     next_epoch: int, authorized_by: Iterable[str]) -> VoterTransition:
    """Validate proposal authorization by a majority of the committed voters.

    The caller must bind authenticated, durable old-config acknowledgements
    to this exact proposal. Committing a transition separately requires the
    joint quorum checked by transition_quorum.
    """
    authorizers = frozenset(authorized_by)
    if (type(next_epoch) is not int or next_epoch != committed.epoch + 1
            or not authorizers <= committed.voters
            or len(authorizers) <= len(committed.voters) // 2):
        raise ValueError("transition is not authorized by the committed configuration")
    return VoterTransition(committed.room_id, committed.epoch, next_epoch,
                           committed.voters, new_voters)


def transition_quorum(transition: VoterTransition, acknowledgements: Iterable[str]) -> bool:
    """Require simultaneous majorities of both configurations during transition."""
    ack = frozenset(acknowledgements)
    return (len(ack & transition.old_voters) > len(transition.old_voters) // 2
            and len(ack & transition.new_voters) > len(transition.new_voters) // 2)



def fenced_recovery_config(committed: VoterConfig, *, survivors: Iterable[str],
                           fenced_removed: Iterable[str], operator_approved: bool,
                           next_epoch: int) -> VoterConfig:
    """Explicit operator recovery after losing a voter majority (#1229).

    Never automatic: heartbeat loss cannot shrink a quorum. The caller attests
    that every removed voter is fenced (cannot vote or write in the old epoch)
    and an operator approved. Returns the next-epoch config; a survivor must
    still bootstrap a fresh durable vote for it, and old-epoch grants never
    count (election_majority binds the epoch). Not a leader lease.
    """
    keep = frozenset(survivors)
    removed = committed.voters - keep
    if (operator_approved is not True or not keep or not keep <= committed.voters
            or not removed or type(next_epoch) is not int
            or next_epoch != committed.epoch + 1
            or frozenset(fenced_removed) != removed):
        raise ValueError("fenced recovery is not authorized for the committed configuration")
    return VoterConfig(committed.room_id, next_epoch, keep)


class DurableVoter:
    """Fixed-config durable vote adapter; call on a disk worker, not the control loop.

    Bootstrap is explicit and exclusive. Reopening missing/corrupt state fails
    closed. A database belongs to exactly one room, configuration and voter.
    The caller must serialize local journal changes with its supplied log tip.
    This is not a leader lease, reconfiguration or receiver-authority proof.
    """

    def __init__(self, path: Path, config: VoterConfig, local_voter: str) -> None:
        if local_voter not in config.voters:
            raise ValueError("local voter is not in committed configuration")
        self.path = Path(path).absolute()
        self.config = config
        self.local_voter = local_voter
        self._binding = (config.room_id, config.epoch, local_voter,
                         json.dumps(sorted(config.voters), separators=(",", ":")))

    def _connect(self) -> sqlite3.Connection:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            raise sqlite3.OperationalError("vote database is missing") from None
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("vote database must not be a symlink")
        # SQLite's rollback journal is named from the database pathname.
        # Hard-link aliases can use different journals for the same bytes;
        # never grant a durable vote through that ambiguous configuration.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("vote database must be a regular, unlinked file")
        # Never implicitly create or reset election state on restart.
        # Vote RPCs answer inside election timing: fail closed fast, never
        # block on a locked ballot (#5758, interactive budget).
        db = connect_bounded(self.path.as_uri() + "?mode=rw", "interactive",
                             uri=True, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=EXTRA")
        except sqlite3.Error:
            db.close()
            raise
        return db

    def bootstrap(self) -> None:
        """Only for an explicitly admitted new voter, never crash recovery."""
        from cache_privacy import ensure_private_directory

        ensure_private_directory(self.path.parent)
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        # Retain even an incomplete bootstrap file on failure: it must not
        # become an empty, eligible voter through an automatic retry.
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE vote (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                room TEXT NOT NULL, epoch INTEGER NOT NULL,
                voter TEXT NOT NULL, members TEXT NOT NULL,
                term INTEGER NOT NULL, candidate TEXT)""")
            db.execute("INSERT INTO vote VALUES (1, ?, ?, ?, ?, 0, NULL)", self._binding)
            db.execute("PRAGMA user_version=1")
        if os.name != "nt":
            fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _read(self, db: sqlite3.Connection) -> VoteState:
        if db.execute("PRAGMA user_version").fetchone() != (1,):
            raise ValueError("unsupported vote database schema")
        row = db.execute(
            "SELECT room, epoch, voter, members, term, candidate FROM vote WHERE singleton=1"
        ).fetchone()
        if (row is None or row[:4] != self._binding
                or type(row[4]) is not int or not 0 <= row[4] <= 2**53 - 1
                or (row[5] is not None and
                    (row[4] == 0 or row[5] not in self.config.voters))):
            raise ValueError("invalid or foreign durable vote state")
        return VoteState(self.config.room_id, self.config.epoch, row[4], row[5])

    def state(self) -> VoteState:
        with closing(self._connect()) as db:
            return self._read(db)

    def consider(self, request: VoteRequest, *, authenticated_sender: str,
                 local_log_term: int, local_log_index: int) -> tuple[VoteState, bool]:
        """Return only after durable commit; I/O failure raises, never grants.

        BEGIN IMMEDIATE serialises read/decide/write across worker instances
        and processes. Persist a higher term even if its candidate is denied.
        """
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = self._read(db)
            new, grant = consider_vote(
                self.config, old, request, local_voter=self.local_voter,
                authenticated_sender=authenticated_sender,
                local_log_term=local_log_term, local_log_index=local_log_index)
            if new != old:
                db.execute("UPDATE vote SET term=?, candidate=? WHERE singleton=1",
                           (new.term, new.voted_for))
            db.commit()
        return new, grant


__all__ = ["Candidate", "PrimaryChanged", "PrimaryTracker", "choose_primary",
           "VoterConfig", "VoteState", "VoteRequest", "consider_vote", "election_majority", "DurableVoter", "VoterTransition", "begin_transition", "transition_quorum",
           "fenced_recovery_config"]
