"""Authoritative room queue store (ARCH-07, #695 first slice): commands in, ordered events out.

Pure and GTK-free. Every change is a command that either produces one numbered
event or is rejected; the queue is always ``replay(events)``. Idempotency keys and
revision fences are enforced here once, so adapters (window, portal, mesh) need not.
The headless core's ``RoomService`` uses this store; the desktop window injects
``room_events.QueueStore`` instead.

Invariants (SCR-Q3, #9373; each has a test in ``tests/test_room_store_properties.py``):

* STABLE-ID: a queued item keeps its id through every move and edit of others.
  Ids are chosen by the caller (the daemon uses the media path).
* UNIQUE: an id appears at most once in Up Next.
* NO-RESURRECTION: a removed item returns only through a new ADD command with a
  new key; a retry or a replayed event never brings it back.
* GAPLESS: event sequence numbers increase by one, starting at 1.
* VALID-LOG: a command that could not be replayed is rejected, never recorded.
The store knows nothing about playback: "playing is not in Up Next" is a view rule.
"""
from __future__ import annotations

import secrets
from collections.abc import Iterable
from contextlib import nullcontext
from dataclasses import dataclass, field, replace

ADD, REMOVE, MOVE, CLEAR = "add", "remove", "move", "clear"

# Retry horizon (#6043): the store answers a repeated command key from memory for the
# most recent MAX_SEEN_KEYS keys, accepted or rejected, so memory stays bounded however
# long the process runs. A client retries within seconds, so it would have to send this
# many distinct commands between an attempt and its retry to fall outside. Beyond the
# horizon a repeat is treated as a new command by a memory-only store. Durable
# committed keys instead live as long as their retained journal records: reusing
# one would create an unrecoverable duplicate key. Rejected keys stay bounded.
MAX_SEEN_KEYS = 10_000
COMPACT_RECORDS = 10_000           # journal segment length that starts a new one (#9374)


class JournalWriteError(RuntimeError):
    """A batch could not be made durable, so nothing changed."""


@dataclass(frozen=True)
class Command:
    kind: str
    key: str                       # idempotency key, unique per user intent
    item: str = ""                 # item id for add/remove/move
    title: str = ""                # add only
    index: int = -1                # move target / add position (-1 = end)
    base_revision: int | None = None   # reject if the queue moved on; None = no fence
    # Move only: ("before" | "after", item id) choices, best first, used instead of ``index``.
    beside: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Event:
    seq: int
    kind: str
    item: str = ""
    title: str = ""
    index: int = -1


@dataclass
class Result:
    ok: bool
    reason: str = ""
    event: Event | None = None
    duplicate: bool = False
    ticket: int = field(default=0, compare=False)  # pending journal commit; 0 = already durable


@dataclass(frozen=True)
class Snapshot:
    """Immutable queue contents and revision from the same event prefix."""

    items: tuple[tuple[str, str], ...]
    revision: int


def index_beside(items: Iterable[str], item: str, beside) -> int | None:
    """Where ``item`` lands next to the first neighbour still queued; None if none is.

    The index is counted without ``item``, which is how every store applies a move.
    """
    others = [entry for entry in items if entry != item]
    for side, neighbour in beside:
        if neighbour in others:
            return others.index(neighbour) + (side == "after")
    return None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate(queue: list[tuple[str, str]], event: Event, ids: set | None = None) -> None:
    """Reject an event the store could never have committed, before any mutation."""
    if not isinstance(event, Event):
        raise ValueError("not a room event")
    if not _is_int(event.seq) or event.seq < 1:
        raise ValueError(f"event seq {event.seq!r} is invalid")
    if event.kind not in (ADD, REMOVE, MOVE, CLEAR):
        raise ValueError(f"unknown event kind {event.kind!r}")
    if not isinstance(event.title, str) or not _is_int(event.index):
        raise ValueError(f"event {event.seq} has a malformed title or index")
    if event.kind == CLEAR:
        return
    if not isinstance(event.item, str) or not event.item:
        raise ValueError(f"event {event.seq} needs a non-empty item id")
    present = event.item in ids if ids is not None else any(e[0] == event.item for e in queue)
    if event.kind == ADD and present:
        raise ValueError(f"event {event.seq} adds duplicate item")
    if event.kind != ADD and not present:
        raise ValueError(f"event {event.seq} targets an unknown item")


def apply(queue: list[tuple[str, str]], event: Event,
          ids: set | None = None) -> list[tuple[str, str]]:
    """Pure transition; replay is a fold of this over the event log.

    Atomic: a malformed event raises ``ValueError`` and the input is untouched.
    ``ids`` is an optional set of the queue's item ids that the caller keeps in step;
    it turns the membership test from a queue scan into a lookup and is advanced here
    only after the event is known to be valid (#6029).
    """
    _validate(queue, event, ids)
    q = list(queue)
    if event.kind == ADD:
        entry = (event.item, event.title)
        q.insert(len(q) if event.index < 0 else min(event.index, len(q)), entry)
        if ids is not None:
            ids.add(event.item)
    elif event.kind == REMOVE:
        q = [e for e in q if e[0] != event.item]
        if ids is not None:
            ids.discard(event.item)
    elif event.kind == MOVE:
        entry = next(e for e in q if e[0] == event.item)
        q.remove(entry)
        q.insert(max(0, min(event.index, len(q))), entry)
    else:
        q = []
        if ids is not None:
            ids.clear()
    return q


def replay(events: list[Event]) -> list[tuple[str, str]]:
    queue: list[tuple[str, str]] = []
    for event in events:
        queue = apply(queue, event)
    return queue


@dataclass
class RoomStore:
    events: list[Event] = field(default_factory=list)
    _seen: dict = field(default_factory=dict)
    journal: object | None = None       # optional durable committed-event log (#1231)
    recovery_notice: str | None = None  # user-visible note when a bad journal tail was quarantined (#2817)
    _folded: tuple | None = field(default=None, init=False, repr=False, compare=False)
    journal_base: int = field(default=0, init=False)  # revision minus the segment's last seq
    _segment_pending: bool = field(default=False, init=False, repr=False, compare=False)
    # No edit since the last rewrite: a queue longer than a segment must not rewrite twice.
    _fresh_segment: bool = field(default=False, init=False, repr=False, compare=False)
    # Only journal-backed committed receipts; bounded by the journal's record
    # limit. Values reference existing events, not copies of their payloads.
    _durable_seen: dict[str, Event] = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    def revision(self) -> int:
        return len(self.events)

    @property
    def journaled(self) -> bool:
        """Whether every accepted edit is being made durable."""
        return self.journal is not None and not self._segment_pending

    def adopt_journal(self, journal) -> bool:
        """Make ``journal`` hold this queue from now on; a failed start is retried by the next edit."""
        self.journal = journal
        self._segment_pending = True
        return self.compact()

    def compact(self, queue=None, revision: int | None = None) -> bool:
        """Atomically start a journal segment holding just ``queue`` (default: the current one).

        Also the one-write commit of a batch: ``queue`` and ``revision`` then describe its result.
        """
        queue = self.queue if queue is None else queue
        stamp = secrets.token_hex(6)
        records = [(Event(n, ADD, item, title), f"compact:{stamp}:{n}")
                   for n, (item, title) in enumerate(queue, 1)]
        if not self.journal.rewrite(records):
            return False
        self.journal_base = (self.revision if revision is None else revision) - len(records)
        self._segment_pending = False
        self._fresh_segment = True
        self._seen.update(self._durable_seen)
        self._durable_seen.clear()  # keys dropped from disk are still answered from memory
        self._trim_seen()
        return True

    def _fold(self) -> tuple[list[tuple[str, str]], set]:
        """The replayed queue and its item-id set, folding only new events (#5970, #6029).

        The cache is reused only while it is the same list, still holds the event it
        last folded at the same position, and has only grown; anything else replays.
        Callers must not mutate the returned values.
        """
        events, total = self.events, len(self.events)
        cached = self._folded
        if (cached is not None and cached[0] is events and 0 < cached[1] <= total
                and events[cached[1] - 1] is cached[2]):
            queue, ids, start = cached[3], cached[4], cached[1]
        else:
            queue, ids, start = [], set(), 0
        if start < total:
            self._folded = None  # a failed fold must not leave a half-advanced id set cached
            for index in range(start, total):
                queue = apply(queue, events[index], ids)
            self._folded = (events, total, events[total - 1], queue, ids)
        elif not total:
            self._folded = None
        return queue, ids

    def seed_fold(self, queue: list[tuple[str, str]], ids: set) -> None:
        """Adopt recovery's already-folded view of all current events."""
        if self.events:
            self._folded = (self.events, len(self.events), self.events[-1], queue, ids)

    @property
    def queue(self) -> list[tuple[str, str]]:
        return list(self._fold()[0])

    def snapshot(self) -> Snapshot:
        """Publish one detached view without exposing mutable replay state."""
        return Snapshot(tuple(self.queue), self.revision)

    def events_since(self, seq: int) -> list[Event]:
        """Events a client at revision ``seq`` is missing (rejoin / catch-up)."""
        return self.events[max(0, int(seq)):]

    def restore_keys(self, records: list[tuple[Event, str]]) -> None:
        """Rebuild idempotency answers from a recovered durable prefix (#1231)."""
        seen = self._durable_seen if self.journal is not None else self._seen
        for event, key in records:
            seen.setdefault(key, event)
        self._trim_seen()

    def _trim_seen(self) -> None:
        """Forget the oldest keys beyond the retry horizon (dicts keep insertion order)."""
        while len(self._seen) > MAX_SEEN_KEYS:
            del self._seen[next(iter(self._seen))]

    def submit(self, cmd: Command, *, wait: bool = True) -> Result:
        """Apply one command. With ``wait=False`` a journaled edit is visible but
        not yet acknowledged: pass the result to ``settle`` outside any lock (#9375)."""
        self.reconcile()
        result = self._submit(cmd)
        return self.settle(result) if wait else result

    def settle(self, result: Result, lock=nullcontext()) -> Result:
        """The answer once the edit is on disk; ``lock`` guards dropping a failed one."""
        if not result.ticket:
            return result
        reason = self.journal.wait(result.ticket)
        if not reason:
            return result
        with lock:
            self.reconcile()
        return Result(False, reason)

    def reconcile(self) -> None:
        """Drop edits a failed group commit refused, so memory matches disk again."""
        keep = getattr(self.journal, "rollback_seq", None)
        if keep is None:
            return
        del self.events[self.journal_base + keep:]
        for key in [k for k, e in self._durable_seen.items() if e.seq > len(self.events)]:
            del self._durable_seen[key]
        self._folded = None
        self._fold()
        self.journal.rolled_back()

    def drain(self, lock=nullcontext()) -> None:
        """Commit pending edits without holding ``lock`` during the sync."""
        drain = getattr(self.journal, "drain", None)
        if drain is not None:
            drain()
            with lock:
                self.reconcile()

    def _compaction_due(self) -> bool:
        return (self.journal is not None and not self._fresh_segment
                and self.revision - self.journal_base >= COMPACT_RECORDS)

    def prepare(self, lock=nullcontext()) -> None:
        """Do any segment rewrite the next edit needs before ``lock`` is taken.

        The caller keeps other writers out; readers may carry on.
        """
        if self._segment_pending or self._compaction_due():
            self.drain(lock)
            self.compact()

    def _submit(self, cmd: Command) -> Result:
        if cmd.key in self._durable_seen:
            # The first attempt may still be waiting for its sync; so must the retry.
            pending = getattr(self.journal, "pending_ticket", None)
            return Result(True, "duplicate", self._durable_seen[cmd.key], duplicate=True,
                          ticket=pending() if pending else 0)
        if cmd.key in self._seen:                      # retry: same answer, no second effect
            first = self._seen[cmd.key]
            if isinstance(first, Result):              # a rejection stays rejected; use a new key to try again
                return Result(False, first.reason, duplicate=True)
            return Result(True, "duplicate", first, duplicate=True)
        result = self._decide(cmd)
        if not result.ok:
            self._seen[cmd.key] = result
            self._trim_seen()
        return result

    def submit_batch(self, key: str, kind: str, paths: list[str], direction: str = "",
                     *, expected_revision: int | None = None,
                     publish=nullcontext()) -> tuple[Event, ...]:
        """Plan the complete selection before publishing one in-memory transaction.

        RoomService keeps other writers out for the whole operation and passes
        its room lock as ``publish``, taken only to apply the result. Use ordinary replay
        events, so replicas/checkpoints need no new wire format. A journal-backed
        store must not split a batch into separately durable writes.
        """
        self.reconcile()
        if (key in self._seen or key in self._durable_seen
                or (expected_revision is not None and expected_revision != self.revision)):
            return ()
        if (kind not in {"remove_many", "move_many"} or not isinstance(paths, (list, tuple))
                or not 1 <= len(paths) <= 1000
                or any(not isinstance(path, str) or not path for path in paths)
                or len(set(paths)) != len(paths)
                or (kind == "move_many" and direction not in {"earlier", "later"})):
            raise ValueError("invalid queue batch")
        selected = set(paths)
        ordered = [item for item, _ in self.queue]
        if not selected.issubset(ordered):
            return self._spend_key(key, "unknown_item")
        planned: list[Event] = []

        def event(action: str, item: str, index: int = -1) -> None:
            planned.append(Event(self.revision + len(planned) + 1, action, item, index=index))

        if kind == "remove_many":
            for item in ordered:
                if item in selected:
                    event(REMOVE, item)
        else:
            step = -1 if direction == "earlier" else 1
            indices = range(1, len(ordered)) if step == -1 else range(len(ordered) - 2, -1, -1)
            for index in indices:
                other = index + step
                if ordered[index] in selected and ordered[other] not in selected:
                    event(MOVE, ordered[index], other)
                    ordered[index], ordered[other] = ordered[other], ordered[index]
        if not planned:
            return self._spend_key(key, "no_change")
        if self.journal is not None:
            if not hasattr(self.journal, "rewrite"):
                raise RuntimeError("Atomic journal batch commit is unavailable")
            queue = self.queue
            for item_event in planned:
                queue = apply(queue, item_event)
            if not self.compact(queue, self.revision + len(planned)):
                raise JournalWriteError("journal_unavailable")
        with publish:
            self.events.extend(planned)
            self._seen[key] = planned[-1]
            self._trim_seen()
            self._fold()
        return tuple(planned)

    def _spend_key(self, key: str, reason: str) -> tuple:
        """A batch that did nothing stays that way: a late redelivery must not act (#9373)."""
        self._seen[key] = Result(False, reason)
        self._trim_seen()
        return ()

    def _decide(self, cmd: Command) -> Result:
        if cmd.base_revision is not None and cmd.base_revision != self.revision:
            return Result(False, "stale_revision")
        # VALID-LOG: one malformed field would poison every later replay.
        if (not isinstance(cmd.item, str) or not isinstance(cmd.title, str)
                or not _is_int(cmd.index)):
            return Result(False, "bad_command")
        ids = self._fold()[1]
        if cmd.kind == ADD:
            if not cmd.item or cmd.item in ids:
                return Result(False, "duplicate_item" if cmd.item else "missing_item")
        elif cmd.kind in (REMOVE, MOVE):
            if cmd.item not in ids:
                return Result(False, "unknown_item")
        elif cmd.kind != CLEAR:
            return Result(False, "unknown_command")
        index = cmd.index
        if cmd.kind == MOVE and cmd.beside:
            # Resolved here, at commit, so the log still holds a plain index (#9371).
            target = index_beside([entry[0] for entry in self._fold()[0]], cmd.item, cmd.beside)
            if target is None:
                return Result(False, "neighbour_gone")
            index = target
        event = Event(self.revision + 1, cmd.kind, cmd.item, cmd.title, index)
        # Commit boundary: an event is committed only once durably journaled, so a
        # failed write never diverges the in-memory queue from the log (#1231).
        if self._segment_pending and not self.compact():
            return Result(False, "journal_unavailable")
        if self._compaction_due():
            self.compact()  # failure leaves the longer segment, which is still valid
        ticket = 0
        stored = True
        if self.journal is not None:
            record = replace(event, seq=event.seq - self.journal_base)
            stage = getattr(self.journal, "stage", None)
            if stage is None:
                stored = self.journal.append(record, cmd.key)
            else:
                ticket = stage(record, cmd.key)
                stored = ticket is not None
        if not stored:
            # An fsynced record with uncertain watermark publication is not
            # a confirmed rejection. Recover before retrying with a new key.
            if getattr(self.journal, "recovery_error", None) == "journal_commit_uncertain":
                return Result(False, "journal_uncertain")
            return Result(False, "journal_unavailable")
        self._fresh_segment = False
        self.events.append(event)
        if self.journal is not None:
            self._durable_seen[cmd.key] = event
        else:
            self._seen[cmd.key] = event
            self._trim_seen()
        return Result(True, event=event, ticket=ticket)


@dataclass
class Replica:
    """A client's copy (UI, portal, mesh peer): folds the event stream, never edits locally.

    Duplicate or already-seen events are ignored; a gap is refused so the caller
    re-fetches ``events_since(replica.revision)`` instead of diverging.
    """
    revision: int = 0
    queue: list[tuple[str, str]] = field(default_factory=list)

    def ingest(self, events: list[Event]) -> bool:
        """Fold new events atomically; a gap or a malformed event changes nothing."""
        try:
            ordered = sorted(events, key=lambda e: e.seq)
        except (AttributeError, TypeError):
            return False
        queue, revision = self.queue, self.revision
        for event in ordered:
            if event.seq <= revision:
                continue
            if event.seq != revision + 1:
                return False
            try:
                queue = apply(queue, event)
            except ValueError:
                return False
            revision = event.seq
        self.queue, self.revision = queue, revision
        return True
