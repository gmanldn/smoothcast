"""Headless receiver-owner seam for the windowless core (#1232, #2007). GTK-free.

``HeadlessOwner`` is the single authority that turns local-API commands into
queue and playback state (``RoomService``) and drives one ``ReceiverPort``.
The port is the only thing that touches a receiver: production adapters
(CASTV2/DLNA, future slices) implement it, tests use fakes. With no port
attached, receiver commands are refused honestly; the queue still works because
the core owns it.
"""
from __future__ import annotations

import secrets
import threading
from typing import Protocol

from room_service import RoomService

OWNER_ID = "core"


class ReceiverPort(Protocol):
    """One bound receiver. Each call returns True only when the receiver accepted it."""

    name: str

    def load(self, media: str) -> bool: ...
    def pause(self) -> bool: ...
    def resume(self) -> bool: ...
    def stop(self) -> bool: ...
    def seek(self, position: float) -> bool: ...
    def set_volume(self, level: float) -> bool: ...


def _refuse(reason: str, command: str) -> dict:
    return {"accepted": False, "reason": reason, "command": command}


class HeadlessOwner:
    def __init__(self, room: RoomService | None = None, port: ReceiverPort | None = None) -> None:
        self.room = room if room is not None else RoomService()
        self._port = port
        self._lock = threading.Lock()

    @property
    def has_receiver(self) -> bool:
        return self._port is not None

    def attach(self, port: ReceiverPort) -> bool:
        """Bind a receiver; refused while another is bound (never two owners)."""
        with self._lock:
            if self._port is not None:
                return False
            self._port = port
            return True

    def detach(self) -> None:
        """Drop the receiver and release ownership; the queue is kept."""
        with self._lock:
            port, self._port = self._port, None
        if port is not None and self.room.snapshot()["playback"]["owner"] == OWNER_ID:
            self._send("release")

    def snapshot(self) -> dict:
        snap = self.room.snapshot()
        snap["receiver"] = getattr(self._port, "name", None)
        return snap

    # -- commands -----------------------------------------------------------
    def handle(self, command: str, args: dict) -> dict:
        if command == "queue.add":
            return self._queue_add(args["media"])
        with self._lock:
            port = self._port
            if port is None:
                return _refuse("no_receiver_owner", command)
            return self._receiver_command(port, command, args)

    def step(self, delta: int) -> dict:
        """Play the queue neighbour ``delta`` places from the current item (next/previous)."""
        command = "next" if delta > 0 else "previous"
        with self._lock:
            port = self._port
            if port is None:
                return _refuse("no_receiver_owner", command)
            snap = self.room.snapshot()
            state = snap["playback"]
            if state["owner"] != OWNER_ID or state["status"] == "idle":
                return _refuse("not_playing", command)
            items = [entry["item"] for entry in snap["queue"]["items"]]
            index = items.index(state["item"]) + delta if state["item"] in items else -1
            if not 0 <= index < len(items):
                return _refuse("no_such_item", command)
            if not port.load(items[index]):
                return _refuse("receiver_rejected", command)
            self._send("play", item=items[index])
            return {"accepted": True, "command": command}

    def _send(self, kind: str, **fields) -> dict:
        return self.room.command({"kind": kind, "key": secrets.token_hex(8),
                                  "owner": OWNER_ID, **fields})

    def _queue_add(self, media: str) -> dict:
        result = self.room.command({"kind": "add", "key": secrets.token_hex(8), "item": media})
        return ({"accepted": True, "command": "queue.add"} if result["ok"]
                else _refuse(result["reason"] or "rejected", "queue.add"))

    def _receiver_command(self, port: ReceiverPort, command: str, args: dict) -> dict:
        state = self.room.snapshot()["playback"]
        mine = state["owner"] == OWNER_ID
        if command == "play":
            return self._play(port, args["media"])
        if command in ("seek", "volume"):
            if command == "seek" and (not mine or args["position"] < 0):
                return _refuse("not_playing" if not mine else "bad_arguments", command)
            ok = (port.seek(args["position"]) if command == "seek"
                  else port.set_volume(args["level"]))
            return {"accepted": True, "command": command} if ok else _refuse("receiver_rejected", command)
        if not mine or state["status"] == "idle":
            return _refuse("not_playing", command)
        if command == "pause" and state["status"] == "paused":
            return {"accepted": True, "command": command}
        if command == "resume" and state["status"] == "playing":
            return {"accepted": True, "command": command}
        if command == "stop":
            ok = port.stop()
            if ok:
                self._send("stop")
                self._send("release")
        elif command == "pause":
            ok = port.pause()
            if ok:
                self._send("pause")
        elif command == "resume":
            ok = port.resume()
            if ok:
                self._send("play", item=state["item"] or "")
        else:
            return _refuse("unknown_command", command)
        return {"accepted": True, "command": command} if ok else _refuse("receiver_rejected", command)

    def _play(self, port: ReceiverPort, media: str) -> dict:
        claim = self._send("claim", receiver=getattr(port, "name", ""))
        if not claim["ok"]:
            return _refuse(claim["reason"] or "receiver_busy", "play")
        if port.load(media):
            self._send("play", item=media)
            return {"accepted": True, "command": "play"}
        self._send("release")  # never leave ownership held for media that did not start
        return _refuse("receiver_rejected", "play")
