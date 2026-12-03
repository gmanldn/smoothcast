"""Authoritative room queue store (ARCH-07, #695 first slice): commands in, ordered events out.

Pure and GTK-free. Every change is a command that either produces one numbered
event or is rejected; the queue is always ``replay(events)``. Idempotency keys and
revision fences are enforced here once, so adapters (window, portal, mesh) need not.
Not wired into the portal yet.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ADD, REMOVE, MOVE, CLEAR = "add", "remove", "move", "clear"


@dataclass(frozen=True)
class Command:
    kind: str
    key: str                       # idempotency key, unique per user intent
    item: str = ""                 # item id for add/remove/move
    title: str = ""                # add only
    index: int = -1                # move target / add position (-1 = end)
    base_revision: int | None = None   # reject if the queue moved on; None = no fence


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


@dataclass(frozen=True)
class Snapshot:
    """Immutable queue contents and revision from the same event prefix."""

    items: tuple[tuple[str, str], ...]
    revision: int


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate(queue: list[tuple[str, str]], event: Event) -> None:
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
    present = any(e[0] == event.item for e in queue)
    if event.kind == ADD and present:
        raise ValueError(f"event {event.seq} adds duplicate item")
    if event.kind != ADD and not present:
        raise ValueError(f"event {event.seq} targets an unknown item")


def apply(queue: list[tuple[str, str]], event: Event) -> list[tuple[str, str]]:
    """Pure transition; replay is a fold of this over the event log.

    Atomic: a malformed event raises ``ValueError`` and the input is untouched.
    """
    _validate(queue, event)
    q = list(queue)
    if event.kind == ADD:
        entry = (event.item, event.title)
        q.insert(len(q) if event.index < 0 else min(event.index, len(q)), entry)
    elif event.kind == REMOVE:
        q = [e for e in q if e[0] != event.item]
    elif event.kind == MOVE:
        entry = next(e for e in q if e[0] == event.item)
        q.remove(entry)
        q.insert(max(0, min(event.index, len(q))), entry)
    else:
        q = []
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

    @property
    def revision(self) -> int:
        return len(self.events)

    @property
    def queue(self) -> list[tuple[str, str]]:
        return replay(self.events)

    def snapshot(self) -> Snapshot:
        """Publish one detached view without exposing mutable replay state."""
        return Snapshot(tuple(self.queue), self.revision)

    def events_since(self, seq: int) -> list[Event]:
        """Events a client at revision ``seq`` is missing (rejoin / catch-up)."""
        return self.events[max(0, int(seq)):]

    def restore_keys(self, records: list[tuple[Event, str]]) -> None:
        """Rebuild idempotency answers from a recovered durable prefix (#1231)."""
        for event, key in records:
            self._seen.setdefault(key, event)

    def submit(self, cmd: Command) -> Result:
        if cmd.key in self._seen:                      # retry: same answer, no second effect
            first = self._seen[cmd.key]
            if isinstance(first, Result):              # a rejection stays rejected; use a new key to try again
                return Result(False, first.reason, duplicate=True)
            return Result(True, "duplicate", first, duplicate=True)
        result = self._decide(cmd)
        if not result.ok:
            self._seen[cmd.key] = result
        return result

    def _decide(self, cmd: Command) -> Result:
        if cmd.base_revision is not None and cmd.base_revision != self.revision:
            return Result(False, "stale_revision")
        ids = [i for i, _ in self.queue]
        if cmd.kind == ADD:
            if not cmd.item or cmd.item in ids:
                return Result(False, "duplicate_item" if cmd.item else "missing_item")
        elif cmd.kind in (REMOVE, MOVE):
            if cmd.item not in ids:
                return Result(False, "unknown_item")
        elif cmd.kind != CLEAR:
            return Result(False, "unknown_command")
        event = Event(self.revision + 1, cmd.kind, cmd.item, cmd.title, cmd.index)
        # Commit boundary: an event is committed only once durably journaled, so a
        # failed write never diverges the in-memory queue from the log (#1231).
        if self.journal is not None and not self.journal.append(event, cmd.key):
            # An fsynced record with uncertain watermark publication is not
            # a confirmed rejection. Recover before retrying with a new key.
            if getattr(self.journal, "recovery_error", None) == "journal_commit_uncertain":
                return Result(False, "journal_uncertain")
            return Result(False, "journal_unavailable")
        self.events.append(event)
        self._seen[cmd.key] = event
        return Result(True, event=event)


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
