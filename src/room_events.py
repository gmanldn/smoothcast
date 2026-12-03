"""Event-sourced queue store (ARCH-07 / #695 first slice). GTK-free, pure.

Every queue change is a command that is validated once, centrally, and
produces numbered, replayable events. State is only ever changed by
``apply``; ``replay(events)`` therefore rebuilds the identical state.

* Idempotency: a repeated ``command_id`` returns the original events and
  changes nothing.
* Revision fence: ``expected_revision`` (optional) rejects a stale edit.
"""
from __future__ import annotations

from typing import Protocol
from dataclasses import dataclass, replace, field


@dataclass(frozen=True)
class Event:
    seq: int
    kind: str  # "added" | "removed" | "moved" | "cleared" | "replaced"
    data: tuple
    cid: str = ""  # command id that produced it ("" for outside edits), kept so idempotency survives a rejoin


@dataclass(frozen=True)
class QueueSnapshot:
    """Queue items and revision from the same point in the event log."""

    items: tuple[str, ...]
    revision: int


@dataclass
class QueueState:
    items: list[str] = field(default_factory=list)
    revision: int = 0


def apply(state: QueueState, event: Event) -> None:
    """The only mutation path for ``QueueState``."""
    if event.seq != state.revision + 1:
        raise ValueError(f"event {event.seq} does not follow revision {state.revision}")
    if event.kind == "added":
        state.items.extend(event.data)
    elif event.kind == "removed":
        if len(event.data) == 1:
            del state.items[event.data[0]]
        else:
            removed = set(event.data)
            state.items[:] = [item for index, item in enumerate(state.items)
                              if index not in removed]
    elif event.kind == "moved":
        src, dst = event.data
        state.items.insert(dst, state.items.pop(src))
    elif event.kind == "replaced":
        state.items[:] = event.data
    elif event.kind == "cleared":
        state.items.clear()
    else:
        raise ValueError(f"unknown event kind {event.kind!r}")
    state.revision = event.seq


def replay(events) -> QueueState:
    state = QueueState()
    for event in events:
        apply(state, event)
    return state


def store_for(window) -> "QueueStore":
    """The window's store, bound to its live ``queue`` list (re-adopted if the list is replaced)."""
    store = getattr(window, "_queue_store", None)
    if store is None:
        store = window._queue_store = QueueStore(window.queue)
    store.sync(window.queue)
    return store


class QueuePort(Protocol):
    """What the portal, mesh and window need from a queue: commands in, state out (#691).

    ``QueueStore`` is the real implementation; tests use a fake with the same surface."""
    @property
    def revision(self) -> int: ...

    def snapshot(self) -> QueueSnapshot: ...

    def submit(self, command_id: str, kind: str, *args, expected_revision: int | None = None) -> tuple: ...
    def has_command(self, command_id: str) -> bool: ...


def _path_list(value) -> tuple:
    """A command's path list: a real list/tuple (a bare string would be split into characters)."""
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise ValueError("expected a list of paths")
    return tuple(value)


def _is_index(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class QueueStore:
    """Validated commands -> ordered events -> state."""

    def __init__(self, items: list[str] | None = None) -> None:
        """``items`` adopts a live list in place (the window's ``queue``) so every holder keeps seeing it."""
        self.state = QueueState(items if items is not None else [])
        self.log: list[Event] = []
        self._seen: dict[str, tuple[Event, ...]] = {}
        self._snapshot = QueueSnapshot((), 0)
        self.sync(self.state.items)  # adopting a non-empty list starts the log with its contents

    @classmethod
    def restore(cls, events) -> "QueueStore":
        """Rejoin: rebuild a store from a replayed log and keep appending to it."""
        store = cls()
        for event in events:
            apply(store.state, event)
            store.log.append(event)
            if event.cid:
                store._seen[event.cid] = store._seen.get(event.cid, ()) + (event,)
        store._snapshot = QueueSnapshot(tuple(store.state.items), store.state.revision)
        return store

    def sync(self, live: list[str]) -> None:
        """Record edits made outside the store (or a replaced list) as one ``replaced`` event."""
        items = tuple(live)
        if live is self.state.items and items == self._snapshot.items:
            return
        event = Event(self.state.revision + 1, "replaced", items)
        self.state.items = live
        self.state.revision = event.seq
        self.log.append(event)
        self._snapshot = QueueSnapshot(items, event.seq)

    @property
    def revision(self) -> int:
        """Revision of the events already applied to the store."""
        return self._snapshot.revision

    def snapshot(self) -> QueueSnapshot:
        """Reconcile any legacy edits, then return the current committed view."""
        self.sync(self.state.items)
        return self._snapshot

    def submit(self, command_id: str, kind: str, *args,
               expected_revision: int | None = None) -> tuple[Event, ...]:
        """Run a command; returns the events it produced (empty for a no-op or rejection)."""
        self.sync(self.state.items)  # outside edits since the last command become an event first
        if command_id in self._seen:
            return self._seen[command_id]
        if expected_revision is not None and expected_revision != self.state.revision:
            return ()  # stale: not remembered, so the caller may retry with a fresh fence
        events = tuple(replace(e, cid=command_id) for e in self._events_for(kind, args))  # may be empty: a validated no-op
        for event in events:
            apply(self.state, event)
            self.log.append(event)
        self._snapshot = QueueSnapshot(tuple(self.state.items), self.state.revision)
        self._seen[command_id] = events
        return events

    def has_command(self, command_id: str) -> bool:
        """Whether this command ID has already been accepted or rejected by the store."""
        return command_id in self._seen

    def _events_for(self, kind: str, args: tuple):
        seq = self.state.revision + 1
        items = self.state.items
        if kind == "add":
            new = tuple(dict.fromkeys(
                p for p in _path_list(args[0])
                if isinstance(p, str) and p and p not in items))
            if new:
                yield Event(seq, "added", new)
        elif kind == "remove":
            index = args[0]
            if _is_index(index) and 0 <= index < len(items):
                yield Event(seq, "removed", (index,))
        elif kind == "remove_many":
            requested = tuple(dict.fromkeys(p for p in _path_list(args[0]) if isinstance(p, str)))
            positions = {path: index for index, path in enumerate(items)}
            indices = sorted(
                (positions[path] for path in requested if path in positions),
                reverse=True,
            )
            if indices:
                yield Event(seq, "removed", tuple(indices))
        elif kind == "replace":
            if (len(args) != 1 or not isinstance(args[0], (list, tuple))
                    or any(not isinstance(path, str) or not path for path in args[0])):
                raise ValueError("replacement queue must be a list of non-empty paths")
            replacement = tuple(dict.fromkeys(args[0]))
            if replacement != tuple(items):
                yield Event(seq, "replaced", replacement)
        elif kind == "move_many":
            selected, direction = set(_path_list(args[0])), args[1]
            if not selected or not selected.issubset(items) or direction not in {"earlier", "later"}:
                return
            ordered = list(items)
            if direction == "earlier":
                for index in range(1, len(ordered)):
                    if ordered[index] in selected and ordered[index - 1] not in selected:
                        ordered[index - 1], ordered[index] = ordered[index], ordered[index - 1]
            else:
                for index in range(len(ordered) - 2, -1, -1):
                    if ordered[index] in selected and ordered[index + 1] not in selected:
                        ordered[index + 1], ordered[index] = ordered[index], ordered[index + 1]
            if ordered != items:
                yield Event(seq, "replaced", tuple(ordered))
        elif kind == "move":
            src, dst = args
            if (_is_index(src) and _is_index(dst)
                    and 0 <= src < len(items) and 0 <= dst < len(items) and src != dst):
                yield Event(seq, "moved", (src, dst))
        elif kind == "clear":
            if items:
                yield Event(seq, "cleared", ())
        else:
            raise ValueError(f"unknown command {kind!r}")
