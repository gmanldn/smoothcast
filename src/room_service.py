"""One JSON facade over RoomStore (queue) and RoomPlayback (ownership) for portal, GTK and mesh adapters (#695).

Every surface sends the same dict and gets the same dict back, so they cannot disagree about rules.
Thread-safe behind one lock; payload fields are type- and length-checked before any command is built.
"""
from __future__ import annotations

import math
import secrets
import threading
import types
from collections.abc import Callable
from typing import Protocol

import room_playback as rp
import room_store as rs

QUEUE_KINDS = frozenset({"add", "remove", "move", "clear"})
PLAYBACK_KINDS = frozenset({
    "claim", "release", "play", "pause", "stop",
    "attach_poller", "detach_poller", "report",
})
MAX_FIELD = 512


class StatusBackend(Protocol):
    def subscribe(self, device: str,
                  listener: Callable[[dict], None]) -> Callable[[], None] | None: ...


def _text(payload: dict, name: str) -> str | None:
    value = payload.get(name, "")
    return value if isinstance(value, str) and len(value) <= MAX_FIELD else None


def _int(payload: dict, name: str, default):
    value = payload.get(name, default)
    return value if (value is default or (isinstance(value, int) and not isinstance(value, bool))) else None


def _position(payload: dict) -> float | None:
    value = payload.get("position")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


class RoomService:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.queue = rs.RoomStore()
        self.playback = rp.PlaybackStore()
        self._poller_receiver: str | None = None
        self._poller_unsubscribe: Callable[[], None] | None = None
        self._poller_token: str | None = None
        self._poller_sequence = 0

    def bind_receiver(self, backend: StatusBackend, receiver: str) -> bool:
        """Attach one backend status stream to this room's playback store.

        Backend callbacks may run on arbitrary worker threads. They only send
        validated commands into the thread-safe store; they never touch GTK.
        """
        if not isinstance(receiver, str) or not receiver or len(receiver) > MAX_FIELD:
            return False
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
            if not isinstance(status, dict):
                return
            if str(status.get("player_state") or "").upper() not in {"PLAYING", "BUFFERING"}:
                return
            position = status.get("current_time")
            normalized = _position({"position": position})
            if normalized is None:
                return
            with self._lock:
                if self._poller_receiver != receiver or self._poller_token != token:
                    return
                if self.playback.state.position == normalized:
                    return
                self._poller_sequence += 1
                sequence = self._poller_sequence
            self.command({
                "kind": "report", "key": f"poller-report:{token}:{sequence}",
                "receiver": receiver, "position": normalized,
            })

        try:
            unsubscribe = backend.subscribe(receiver, on_status)
        except BaseException:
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

    def command(self, payload) -> dict:
        """Apply one command dict. Returns ``{ok, reason, duplicate, revision}``; never raises on bad input."""
        if not isinstance(payload, dict):
            return self._reject("bad_payload")
        kind, key = payload.get("kind"), _text(payload, "key")
        if not isinstance(kind, str) or not key:
            return self._reject("bad_payload")
        fields = {n: _text(payload, n) for n in ("item", "title", "owner", "receiver")}
        index, base = _int(payload, "index", -1), _int(payload, "base_revision", None)
        if None in fields.values() or index is None or (payload.get("base_revision") is not None and base is None):
            return self._reject("bad_payload")
        item, title, owner = fields["item"] or "", fields["title"] or "", fields["owner"] or ""  # None rejected above
        receiver = fields["receiver"] or ""
        position = _position(payload) if kind == "report" else None
        if kind in {"attach_poller", "detach_poller", "report"} and not receiver:
            return self._reject("bad_payload")
        if kind == "report" and position is None:
            return self._reject("bad_payload")
        with self._lock:
            if kind in QUEUE_KINDS:
                result = self.queue.submit(rs.Command(kind, key, item, title, index, base))
                revision = self.queue.revision
            elif kind in PLAYBACK_KINDS:
                result = self._playback(kind, key, owner, receiver, item, position, base)
                revision = self.playback.state.revision
            else:
                return self._reject("unknown_kind")
        return {"ok": result.ok, "reason": result.reason, "duplicate": result.duplicate, "revision": revision}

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

    def snapshot(self) -> dict:
        with self._lock:
            state = self.playback.state
            return {
                "queue": {"revision": self.queue.revision, "items": [{"item": i, "title": t} for i, t in self.queue.queue]},
                "playback": {"revision": state.revision, "owner": state.owner,
                             "status": state.status, "item": state.media,
                             "position": state.position, "poller": state.poller},
            }

    @staticmethod
    def _reject(reason: str) -> dict:
        return {"ok": False, "reason": reason, "duplicate": False, "revision": -1}
