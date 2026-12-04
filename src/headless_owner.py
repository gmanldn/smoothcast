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
from collections.abc import Callable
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


def _record(event_type: str) -> None:
    """Count a cast event in the activity store as the GTK app does (#3330); never raises."""
    import install_store  # deferred: keeps the owner importable without the store
    install_store.record_event(event_type)


def run_in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="sc-owner-load", daemon=True).start()


class HeadlessOwner:
    """``spawn`` runs ``port.load`` off the caller: a slow LOAD (encoder start, HLS
    verification) must not hold the owner scheduler. Without it, play is synchronous."""

    def __init__(self, room: RoomService | None = None, port: ReceiverPort | None = None,
                 spawn: Callable[[Callable[[], None]], None] | None = None, *,
                 status: Callable[[Callable[[object], None]], object] | None = None,
                 settings: Callable[[], dict] | None = None) -> None:
        """``status(on_event)`` builds the receiver status watcher (``receiver_watch.
        ReceiverStatus`` in the daemon): armed per item, started once the port connects.
        ``settings()`` is the user's live config (autonext, loop) for the finish plan."""
        self.room = room if room is not None else RoomService()
        self._port = port
        self._spawn = spawn
        self.last_error = ""
        self._lock = threading.Lock()
        self._status = status(self._on_status_event) if status is not None else None
        self.settings: Callable[[], dict] = settings or dict
        # Called after a receiver-status outcome changed the room, as the local API's
        # on_change is after a command: the portal republishes, the queue is saved.
        self.on_change: Callable[[], None] | None = None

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
        if self._status is not None:
            self._status.close()
        if port is not None and self.room.snapshot()["playback"]["owner"] == OWNER_ID:
            self._send("release")

    def snapshot(self) -> dict:
        snap = self.room.snapshot()
        snap["receiver"] = getattr(self._port, "name", None)
        snap["last_error"] = self.last_error
        return snap

    def receiver_view(self) -> dict:
        """Host, state, has_info and active of the bound receiver (an offline stub if none)."""
        view = getattr(self._port, "view", None)
        if self._port is None or view is None:
            return {"host": "", "state": "OFFLINE", "has_info": False, "active": False}
        return view()

    # -- commands -----------------------------------------------------------
    def handle(self, command: str, args: dict) -> dict:
        if command == "queue.add":
            return self._queue_add(args["media"])
        if command != "play":
            # Let a pending LOAD settle outside the lock: holding it here would queue every
            # other command (play, stop, detach) behind one slow LOAD (#3343).
            wait_loaded = getattr(self._port, "wait_loaded", None)
            if wait_loaded is not None:
                wait_loaded()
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
            _record("cast_start")
            self._arm(items[index])
            self._start_status(port)
            if not port.load(items[index]):
                _record("cast_failed")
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
            self._disarm()  # our own stop is not an outcome to report
            ok = port.stop()
            if ok:
                _record("cast_stop")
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
        _record("cast_start")
        if self.room.snapshot()["playback"]["owner"] == OWNER_ID:
            self._send("release")  # switching media: we already own the receiver
        claim = self._send("claim", receiver=getattr(port, "name", ""))
        if not claim["ok"]:
            _record("cast_failed")
            return _refuse(claim["reason"] or "receiver_busy", "play")
        self.last_error = ""
        self._arm(media)  # before the LOAD: a short item can finish before load() returns
        if self._spawn is not None:
            self._send("play", item=media)  # accepted now; a failed LOAD releases below
            getattr(port, "begin_load", lambda: None)()
            self._spawn(lambda: self._finish_load(port, media))
            return {"accepted": True, "command": "play"}
        self._start_status(port)
        if port.load(media):
            self._send("play", item=media)
            return {"accepted": True, "command": "play"}
        self._send("release")  # never leave ownership held for media that did not start
        _record("cast_failed")
        return _refuse("receiver_rejected", "play")

    def _finish_load(self, port: ReceiverPort, media: str) -> None:
        self._start_status(port)
        try:
            ok = port.load(media)
        except Exception:  # noqa: BLE001 - a port failure is a refused LOAD, never a crashed worker
            ok = False
        if not ok:
            _record("cast_failed")
        state = self.room.snapshot()["playback"]
        if not ok and state["owner"] == OWNER_ID and state["item"] == media:
            self.last_error = "The receiver did not accept the media."
            self._send("release")

    # -- receiver status (#3369) -----------------------------------------------
    def _arm(self, item: str) -> None:
        if self._status is not None:
            self._status.arm(item)

    def _disarm(self) -> None:
        if self._status is not None:
            self._status.disarm()

    def _start_status(self, port: ReceiverPort) -> None:
        """Subscribe once the receiver is connected, before the LOAD goes out."""
        connect = getattr(port, "connect", None)
        if self._status is None or connect is None:
            return
        try:
            device = connect()
        except Exception:  # noqa: BLE001 - the LOAD that follows reports the failure
            return
        self._status.start(device)

    def _on_status_event(self, event) -> None:
        """Called on the status feed's thread: act on the owner's worker, never there."""
        (self._spawn or (lambda work: work()))(lambda: self._apply_status(event))

    def _apply_status(self, event) -> None:
        """finished: the desktop's finish plan (next item, repeat) or idle with the
        receiver kept; failed / lost: report, release, retire the stream."""
        import receiver_watch  # deferred: engine imports stay out of a receiver-less daemon
        with self._lock:
            port = self._port
            snap = self.room.snapshot()
            state = snap["playback"]
            if (port is None or state["owner"] != OWNER_ID or state["item"] != event.item
                    or state["status"] == "idle"):
                return  # superseded: the user stopped, switched or the receiver went away
            if event.kind == receiver_watch.FINISHED:
                items = [entry["item"] for entry in snap["queue"]["items"]]
                following = receiver_watch.next_item(event.item, items, self.settings())
                if following:
                    self._play(port, following)
                    port = None  # the next item owns the stream now: nothing to retire
                else:
                    self._send("stop")  # nothing plays now; the receiver stays ours
            else:
                self.last_error = event.detail or "The receiver stopped playing."
                if event.kind == receiver_watch.FAILED:
                    _record("cast_failed")
                self._send("stop")
                self._send("release")
        retire = getattr(port, "retire", None)
        if retire is not None:
            retire()
        if self.on_change is not None:
            self.on_change()
