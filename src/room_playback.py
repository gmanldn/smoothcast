"""Event-sourced playback + receiver ownership (ARCH-07 / #695). GTK-free, pure.

Same contract as ``room_events``: validated commands -> numbered events ->
``apply`` is the only mutation, ``replay`` rebuilds the state. Adds:

* Ownership: one owner at a time; only the owner may play/pause/stop/release.
* Single poller per receiver: ``attach_poller`` fails for a second poller by
  construction, and only the attached poller's ``report`` is accepted.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class PlaybackEvent:
    seq: int
    kind: str  # claimed | released | playing | paused | stopped | reported | poller_attached | poller_detached
    data: tuple
    cid: str = ""  # command id that produced it ("" for outside edits), kept so idempotency survives a rejoin


@dataclass
class PlaybackState:
    owner: str | None = None
    media: str | None = None
    status: str = "idle"  # idle | playing | paused
    position: float = 0.0
    poller: str | None = None
    revision: int = 0


_STATUSES = frozenset({"playing", "paused", "idle", "unknown"})


def _position_ok(value) -> bool:
    """A real, finite, non-negative offset (bool, NaN, inf and negatives are corrupt)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:  # an int too large for a float
        return False


def _validate(event: PlaybackEvent) -> None:
    """Reject a malformed event before any mutation (a corrupt journal must not half-apply)."""
    kind, data = event.kind, event.data
    if not isinstance(data, (tuple, list)):
        raise ValueError(f"event {event.seq} data must be a sequence")
    if kind in ("claimed", "poller_attached"):
        if len(data) < 1 or not isinstance(data[0], str) or not data[0]:
            raise ValueError(f"event {event.seq} needs a non-empty actor")
    elif kind == "playing":
        if (len(data) < 2 or not isinstance(data[0], str) or not data[0]
                or not _position_ok(data[1])):
            raise ValueError(f"event {event.seq} has an invalid media or position")
    elif kind == "position":
        if len(data) < 1 or not _position_ok(data[0]):
            raise ValueError(f"event {event.seq} has an invalid position")
    elif kind == "reported":
        if (len(data) != 3 or data[0] not in _STATUSES
                or (data[1] is not None and not isinstance(data[1], str))
                or (data[2] is not None and not _position_ok(data[2]))):
            raise ValueError(f"event {event.seq} has an invalid report")
    elif kind not in ("released", "paused", "stopped", "poller_detached"):
        raise ValueError(f"unknown event kind {kind!r}")


def apply(state: PlaybackState, event: PlaybackEvent) -> None:
    """The only mutation path. Atomic: a rejected event changes nothing."""
    if event.seq != state.revision + 1:
        raise ValueError(f"event {event.seq} does not follow revision {state.revision}")
    _validate(event)
    kind, data = event.kind, event.data
    if kind == "claimed":
        state.owner = data[0]
    elif kind == "released":
        state.owner, state.media, state.status, state.position = None, None, "idle", 0.0
    elif kind == "playing":
        state.media, state.status = data[0], "playing"
        state.position = data[1]
    elif kind == "paused":
        state.status = "paused"
    elif kind == "stopped":
        state.media, state.status, state.position = None, "idle", 0.0
    elif kind == "position":
        state.position = data[0]
    elif kind == "reported":
        status, media, position = data
        state.status = status
        if status == "idle":
            state.media, state.position = None, 0.0
        else:
            if media is not None:
                state.media = media
            if position is not None:
                state.position = position
    elif kind == "poller_attached":
        state.poller = data[0]
    elif kind == "poller_detached":
        state.poller = None
    else:
        raise ValueError(f"unknown event kind {kind!r}")
    state.revision = event.seq


def replay(events) -> PlaybackState:
    state = PlaybackState()
    for event in events:
        apply(state, event)
    return state


class PlaybackStore:
    def __init__(self) -> None:
        self.state = PlaybackState()
        self.log: list[PlaybackEvent] = []
        self._seen: dict[str, tuple[PlaybackEvent, ...]] = {}

    @classmethod
    def restore(cls, events) -> "PlaybackStore":
        """Rejoin: rebuild a store from a replayed log and keep appending to it."""
        store = cls()
        for event in events:
            apply(store.state, event)
            store.log.append(event)
            if event.cid:
                store._seen[event.cid] = store._seen.get(event.cid, ()) + (event,)
        return store

    def submit(self, command_id: str, kind: str, actor: str, *args,
               expected_revision: int | None = None) -> tuple[PlaybackEvent, ...]:
        """Run a command for ``actor``; rejected or no-op commands return ``()``."""
        if command_id in self._seen:
            return self._seen[command_id]
        if expected_revision is not None and expected_revision != self.state.revision:
            return ()
        try:
            events = tuple(replace(e, cid=command_id) for e in self._events_for(kind, actor, args))
        except (IndexError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"malformed {kind!r} command: {exc}") from exc
        for event in events:
            apply(self.state, event)
            self.log.append(event)
        self._seen[command_id] = events
        return events

    def _events_for(self, kind: str, actor: str, args: tuple):
        s, seq = self.state, self.state.revision + 1
        owns = s.owner == actor
        if kind == "claim":
            if s.owner is None:
                yield PlaybackEvent(seq, "claimed", (actor,))
        elif kind == "release":
            if owns:
                yield PlaybackEvent(seq, "released", ())
        elif kind == "play":
            if owns:
                media = args[0]
                start = args[1] if len(args) > 1 else 0.0
                if not isinstance(media, str) or not media or not _position_ok(start):
                    raise ValueError("play needs a media id and a finite non-negative offset")
                yield PlaybackEvent(seq, "playing", (media, float(start)))
        elif kind == "pause":
            if owns and s.status == "playing":
                yield PlaybackEvent(seq, "paused", ())
        elif kind == "stop":
            if owns and s.status != "idle":
                yield PlaybackEvent(seq, "stopped", ())
        elif kind == "attach_poller":
            if s.poller is None:
                yield PlaybackEvent(seq, "poller_attached", (actor,))
        elif kind == "detach_poller":
            if s.poller == actor:
                yield PlaybackEvent(seq, "poller_detached", ())
        elif kind == "report":
            if s.poller != actor:
                return
            if len(args) == 1:
                position = args[0]
                if not _position_ok(position):
                    return
                position = float(position)
                if s.status == "playing" and position != s.position:
                    yield PlaybackEvent(seq, "position", (position,))
                return
            status, media, position = args
            if position is None:
                value = None
            else:
                if isinstance(position, bool) or not isinstance(position, (int, float)):
                    return
                try:
                    value = float(position)
                except OverflowError:
                    return
                if not math.isfinite(value) or value < 0:
                    return
            if (status not in {"playing", "paused", "idle", "unknown"}
                    or (media is not None and not isinstance(media, str))):
                return
            if status == "idle":
                media, value = None, 0.0
            if (status, media, value) != (s.status, s.media, s.position):
                yield PlaybackEvent(seq, "reported", (status, media, value))
        else:
            raise ValueError(f"unknown command {kind!r}")
