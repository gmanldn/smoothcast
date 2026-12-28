"""One JSON facade over RoomStore (queue) and RoomPlayback (ownership) for portal, GTK and mesh adapters (#695).

Every surface sends the same dict and gets the same dict back, so they cannot disagree about rules.
Thread-safe behind one lock; payload fields are type- and length-checked before any command is built.
"""
from __future__ import annotations

import hashlib
import math
import secrets
import threading
import types
from collections.abc import Callable
from typing import Protocol

from queue_successor import SuccessorMemory
import room_journal
from room_events import QueuePort, index_beside
import room_playback as rp
import room_store as rs

QUEUE_KINDS = frozenset({"add", "remove", "move", "clear"})
PLAYBACK_KINDS = frozenset({
    "claim", "release", "play", "pause", "stop",
    "attach_poller", "detach_poller", "report",
})
MAX_FIELD = 512
# A queued item is a local file path; it must accept every path the room checkpoint
# may save (room_checkpoint.MAX_PATH_CHARS), or a restore would refuse a saved item.
MAX_ITEM = 4096


class StatusBackend(Protocol):
    def subscribe(self, device: str,
                  listener: Callable[[dict], None]) -> Callable[[], None] | None: ...


def _text(payload: dict, name: str, limit: int = MAX_FIELD) -> str | None:
    value = payload.get(name, "")
    return value if isinstance(value, str) and len(value) <= limit else None


def _int(payload: dict, name: str, default):
    value = payload.get(name, default)
    return value if (value is default or (isinstance(value, int) and not isinstance(value, bool))) else None


def _beside(payload: dict) -> tuple[tuple[str, str], ...] | None:
    """A move's neighbour choices, best first; None when malformed (#9371)."""
    value = payload.get("beside", ())
    if not isinstance(value, (list, tuple)) or len(value) > 3:
        return None
    for choice in value:
        if (not isinstance(choice, (list, tuple)) or len(choice) != 2
                or choice[0] not in ("before", "after")
                or not isinstance(choice[1], str) or not 1 <= len(choice[1]) <= MAX_ITEM):
            return None
    return tuple((side, item) for side, item in value)


def _position(payload: dict) -> float | None:
    value = payload.get("position")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


class RoomService:
    def __init__(self, *, queue_store: QueuePort | None = None) -> None:
        self._lock = threading.Lock()
        # Keeps queue writers apart while a segment is rewritten without _lock
        # (#9375). Taken before _lock, and never held while waiting for a commit.
        self._writers = threading.Lock()
        # The desktop injects its live-list QueueStore so GTK and portal
        # commands share the same queue events and revision. Standalone users
        # retain the pure RoomStore backend for model-level tests and tools.
        self._queue_backend = queue_store
        self.queue = queue_store if queue_store is not None else rs.RoomStore()
        self.playback = rp.PlaybackStore()
        self.successors = SuccessorMemory()  # who followed a removed item (#5990)
        self._poller_receiver: str | None = None
        self._poller_unsubscribe: Callable[[], None] | None = None
        self._poller_token: str | None = None
        self._poller_sequence = 0
        self._observer_token = secrets.token_hex(12)

    def start_journal(self, path) -> None:
        """From now on an edit is acknowledged only once it is on disk (#9374)."""
        with self._lock:
            if self._queue_backend is None:
                self.queue.adopt_journal(room_journal.RoomJournal(path))

    @property
    def journaled(self) -> bool:
        return self._queue_backend is None and self.queue.journaled

    def bind_receiver(self, backend: StatusBackend, receiver: str) -> bool:
        """Attach one backend status stream to this room's playback store.

        Backend callbacks may run on arbitrary worker threads. They only send
        validated commands into the thread-safe store; they never touch GTK.
        """
        if not isinstance(receiver, str) or not receiver or len(receiver) > MAX_FIELD:
            return False
        with self._lock:
            previous = self._poller_receiver
            if previous is not None:
                return previous == receiver and self._poller_unsubscribe is not None
        token = secrets.token_hex(12)
        with self._lock:
            if self._poller_receiver is not None:
                return False
            # Reserve before calling user/backend code, which may synchronously
            # publish its current status from inside subscribe().
            self._poller_receiver = receiver
            self._poller_token = token
        attached = self.command({
            "kind": "attach_poller", "key": f"poller-attach:{token}",
            "receiver": receiver,
        })
        if not attached["ok"]:
            with self._lock:
                if self._poller_token == token:
                    self._poller_receiver = None
                    self._poller_token = None
            return False

        def on_status(status: dict) -> None:
            with self._lock:
                if self._poller_receiver != receiver or self._poller_token != token:
                    return
            self.observe_receiver_status(receiver, status)

        try:
            unsubscribe = backend.subscribe(receiver, on_status)
        except BaseException:  # noqa: BLE001 - cleanup then re-raise unchanged
            self.unbind_receiver(receiver)
            raise
        if unsubscribe is None:
            self.unbind_receiver(receiver)
            return False
        with self._lock:
            if self._poller_receiver == receiver and self._poller_token == token:
                self._poller_unsubscribe = unsubscribe
                return True
        # An unbind raced a slow subscribe. Do not leave an orphan callback.
        unsubscribe()
        return False

    def unbind_receiver(self, receiver: str) -> bool:
        """Detach only the currently bound receiver and ignore late callbacks."""
        with self._lock:
            if self._poller_receiver != receiver or self._poller_token is None:
                return False
            token = self._poller_token
            unsubscribe = self._poller_unsubscribe
            self._poller_receiver = None
            self._poller_unsubscribe = None
            self._poller_token = None
        try:
            if unsubscribe is not None:
                unsubscribe()
        finally:
            self.command({
                "kind": "detach_poller", "key": f"poller-detach:{token}",
                "receiver": receiver,
            })
        return True

    def observe_receiver_status(self, receiver: str, status: dict | None) -> None:
        """Record an observation from the app's existing receiver status watcher."""
        if not isinstance(receiver, str) or not receiver or len(receiver) > MAX_FIELD:
            return
        with self._lock:
            bound_receiver = self._poller_receiver
        if bound_receiver is not None and bound_receiver != receiver:
            self.unbind_receiver(bound_receiver)
        with self._lock:
            current = self.playback.state.poller
            if current != receiver:
                if current is not None:
                    self._poller_sequence += 1
                    self.playback.submit(
                        f"observer-detach:{self._observer_token}:{self._poller_sequence}",
                        "detach_poller", current,
                    )
                self._poller_sequence += 1
                attached = self.playback.submit(
                    f"observer-attach:{self._observer_token}:{self._poller_sequence}",
                    "attach_poller", receiver,
                )
                if not attached:
                    return
            player_state = (str(status.get("player_state") or "").upper()
                            if isinstance(status, dict) else "")
            normalized_status = {
                "PLAYING": "playing", "BUFFERING": "playing",
                "PAUSED": "paused", "IDLE": "idle",
            }.get(player_state, "unknown")
            media_value = None
            position = None
            if isinstance(status, dict):
                media_value = status.get("content_id") or status.get("title")
                if not isinstance(media_value, str):
                    media_value = None
                elif len(media_value) > MAX_FIELD:
                    media_value = media_value[:MAX_FIELD]
                position = _position({"position": status.get("current_time")})
            state = self.playback.state
            expected_media = None if normalized_status == "idle" else media_value or state.media
            expected_position = (0.0 if normalized_status == "idle" else
                                 state.position if position is None else position)
            if (normalized_status, expected_media, expected_position) == (
                    state.status, state.media, state.position):
                return
            self._poller_sequence += 1
            self.playback.submit(
                f"observer-report:{self._observer_token}:{self._poller_sequence}",
                "report", receiver, normalized_status, media_value, position,
            )

    def detach_observer(self) -> None:
        """Release the active receiver subscription or observation poller."""
        with self._lock:
            bound_receiver = self._poller_receiver
            current = self.playback.state.poller
        if bound_receiver is not None:
            self.unbind_receiver(bound_receiver)
        elif current is not None:
            with self._lock:
                if self.playback.state.poller != current:
                    return
                self._poller_sequence += 1
                self.playback.submit(
                    f"observer-detach:{self._observer_token}:{self._poller_sequence}",
                    "detach_poller", current,
                )

    def command(self, payload) -> dict:
        """Apply one command dict. Returns ``{ok, reason, duplicate, revision}``; never raises on bad input."""
        if not isinstance(payload, dict):
            return self._reject("bad_payload")
        kind, key = payload.get("kind"), _text(payload, "key")
        if not isinstance(kind, str) or not key:
            return self._reject("bad_payload")
        fields = {n: _text(payload, n, MAX_ITEM if n == "item" else MAX_FIELD)
              for n in ("item", "title", "owner", "receiver")}
        index, base = _int(payload, "index", -1), _int(payload, "base_revision", None)
        if None in fields.values() or index is None or (payload.get("base_revision") is not None and base is None):
            return self._reject("bad_payload")
        item, title, owner = fields["item"] or "", fields["title"] or "", fields["owner"] or ""  # None rejected above
        receiver = fields["receiver"] or ""
        beside = _beside(payload)
        if beside is None or (beside and kind != "move"):
            return self._reject("bad_payload")
        position = _position(payload) if kind == "report" else None
        if kind in {"attach_poller", "detach_poller", "report"} and not receiver:
            return self._reject("bad_payload")
        if kind == "report" and position is None:
            return self._reject("bad_payload")
        if kind in QUEUE_KINDS:
            result, revision = self._queue_command(rs.Command(kind, key, item, title, index, base, beside))
        elif kind in PLAYBACK_KINDS:
            with self._lock:
                result = self._playback(kind, key, owner, receiver, item, position, base)
                revision = self.playback.state.revision
        else:
            return self._reject("unknown_kind")
        return {"ok": result.ok, "reason": result.reason, "duplicate": result.duplicate, "revision": revision}

    def _queue_command(self, command: rs.Command):
        backend = self._queue_backend
        with self._writers:
            if backend is None:
                self.queue.prepare(self._lock)
            with self._lock:
                before = self._queue_paths()
                if backend is not None:
                    result = self._live_queue_command(backend, command.kind, command.key,
                                                      command.item, command.index,
                                                      command.base_revision, command.beside)
                else:
                    result = self.queue.submit(command, wait=False)
                self.successors.note(before, self._queue_paths())
                revision = backend.revision if backend is not None else self.queue.revision
        if backend is None and result.ticket:
            # Acknowledge only after the shared sync, waited for with no lock held.
            settled = self.queue.settle(result, self._lock)
            if settled is not result:
                result, revision = settled, self.queue_revision()
        return result, revision

    def flush(self) -> None:
        """Commit edits that are visible but still waiting for their sync."""
        if self._queue_backend is None:
            self.queue.drain(self._lock)

    def forget_successor(self, item: str) -> None:
        """A new cast of a removed item starts afresh: its old neighbour does not follow."""
        with self._lock:
            if item not in self._queue_paths():
                self.successors.forget(item)

    def submit_queue(self, command_id: str, kind: str, *args,
                     expected_revision: int | None = None) -> tuple:
        """Submit a queue edit through the authoritative room backend."""
        if self._queue_backend is not None:
            with self._lock:
                before = self._queue_paths()
                events = self._queue_backend.submit(
                    command_id, kind, *args, expected_revision=expected_revision)
                self.successors.note(before, self._queue_paths())
                return events
        if kind not in {"remove_many", "move_many"}:
            raise RuntimeError("RoomService has no live desktop queue backend")
        with self._writers:
            self.queue.prepare(self._lock)
            self.queue.drain(self._lock)
            with self._lock:
                before = self._queue_paths()
            events = self.queue.submit_batch(command_id, kind, *args,
                                             expected_revision=expected_revision,
                                             publish=self._lock)
            with self._lock:
                self.successors.note(before, self._queue_paths())
        return events

    def _queue_paths(self) -> list[str]:
        if self._queue_backend is not None:
            return list(self._queue_backend.snapshot().items)
        return [item for item, _title in self.queue.queue]

    def _live_queue_command(self, queue: QueuePort, kind: str, key: str, item: str,
                            index: int, base: int | None, beside=()):
        """Translate the JSON queue command to the app's shared path-list store."""
        snapshot = queue.snapshot()
        items = snapshot.items
        duplicate = queue.has_command(key)
        if duplicate:
            return types.SimpleNamespace(ok=True, reason="duplicate", duplicate=True)
        if base is not None and base != snapshot.revision:
            return types.SimpleNamespace(ok=False, reason="stale_revision", duplicate=False)
        if kind == "add":
            if not item:
                return types.SimpleNamespace(ok=False, reason="missing_item", duplicate=False)
            if item in items:
                queue.submit(key, "add", [item], expected_revision=base)
                return types.SimpleNamespace(ok=False, reason="duplicate_item", duplicate=False)
            if isinstance(index, int) and not isinstance(index, bool) and 0 <= index <= len(items):
                # Durable priority intent (#4407): insert after the current item
                # instead of appending. One revision-fenced event either way.
                events = queue.submit(key, "add_at", [item], index, expected_revision=base)
            else:
                events = queue.submit(key, "add", [item], expected_revision=base)
            ok, reason = bool(events), ""
        elif kind == "remove":
            if item not in items:
                queue.submit(key, "remove", -1, expected_revision=base)
                return types.SimpleNamespace(ok=False, reason="unknown_item", duplicate=False)
            events = queue.submit(key, "remove", items.index(item), expected_revision=base)
            ok, reason = bool(events), ""
        elif kind == "move":
            if item not in items:
                queue.submit(key, "move", -1, index, expected_revision=base)
                return types.SimpleNamespace(ok=False, reason="unknown_item", duplicate=False)
            if beside:
                target = index_beside(items, item, beside)
                if target is None:
                    queue.submit(key, "move", -1, -1, expected_revision=base)
                    return types.SimpleNamespace(ok=False, reason="neighbour_gone", duplicate=False)
                index = target
            if not 0 <= index < len(items):
                queue.submit(key, "move", items.index(item), index, expected_revision=base)
                return types.SimpleNamespace(ok=False, reason="bad_index", duplicate=False)
            events = queue.submit(key, "move", items.index(item), index, expected_revision=base)
            ok, reason = True, ""
        else:  # clear is a valid no-op when the shared queue is already empty.
            events = queue.submit(key, "clear", expected_revision=base)
            ok, reason = True, ""
        return types.SimpleNamespace(ok=ok, reason=reason, duplicate=False)

    def _playback(self, kind: str, key: str, owner: str, receiver: str, item: str,
                  position: float | None, base: int | None):
        """Run one ownership command on the event-sourced store and map it to the facade's result shape."""
        store = self.playback
        duplicate = key in store._seen
        poller_command = kind in {"attach_poller", "detach_poller", "report"}
        actor = receiver if poller_command else owner
        args = (item,) if kind == "play" else (position,) if kind == "report" else ()
        if base is not None and base != store.state.revision and not duplicate:
            return types.SimpleNamespace(ok=False, reason="stale_revision", duplicate=False)
        events = store.submit(key, kind, actor, *args)
        if events:
            return types.SimpleNamespace(ok=True, reason="", duplicate=duplicate)
        held = kind == "claim" and store.state.owner not in (None, owner)
        return types.SimpleNamespace(ok=False, reason="receiver_busy" if held else "rejected", duplicate=duplicate)

    def queue_revision(self) -> int:
        """Read the queue fence without projecting or hashing every media path."""
        with self._lock:
            if self._queue_backend is not None:
                return self._queue_backend.snapshot().revision
            return self.queue.revision

    def snapshot(self) -> dict:
        with self._lock:
            state = self.playback.state
            if self._queue_backend is not None:
                queue = self._queue_backend.snapshot()
            else:
                queue = self.queue.snapshot()
            # The shared desktop queue stores host paths; snapshots expose
            # only stable opaque IDs so a later adapter cannot leak them.
            if self._queue_backend is not None:
                queue_items = [{"item": hashlib.sha256(item.encode("utf-8", "surrogatepass")).hexdigest()[:12],
                                "title": ""}
                               for item in queue.items]
            else:
                queue_items = [{"item": item, "title": title}
                               for item, title in queue.items]
            return {
                "queue": {"revision": queue.revision, "items": queue_items},
                "playback": {"revision": state.revision, "owner": state.owner,
                             "status": state.status, "item": state.media,
                             "position": state.position, "poller": state.poller},
            }

    @staticmethod
    def _reject(reason: str) -> dict:
        return {"ok": False, "reason": reason, "duplicate": False, "revision": -1}
