"""Experimental single-target real Cast worker behind the private agent IPC.

The existing engine performs LOAD and confirmation. One serial dispatch lane,
separate from the agent's event/hello lock, owns all receiver effects. Only
local files, first LOAD, replacement LOAD after a confirmed STOP or natural
finish, pause/resume and explicit STOP are admitted. No fake buffer readiness, orphan takeover,
automatic queue advancement or production routing.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import suppress
from copy import deepcopy
import hashlib
import ipaddress
import math
import os
from pathlib import Path
import sys
import threading
import time

import cast_agent_protocol as proto
import paths
from media_worker_reservation import canonical_cast_uuid, reserve_cast_target

REAL_FLAG = "SMOOTHCAST_REAL_CAST_WORKER"
RECEIPTS = 256
CONFIRM_SECONDS = 2.0


def _identity(info, url):
    if not isinstance(info, dict) or info.get("content_id") != url:
        return None
    app, media = info.get("receiver_session_id"), info.get("media_session_id")
    if not isinstance(app, str) or not app or type(media) is not int or media <= 0:
        return None
    return url, app, media


def _finished(info):
    """A natural end only: the receiver says FINISHED and nothing suggests a takeover."""
    return (str(info.get("player_state", "")).upper() == "IDLE"
            and str(info.get("idle_reason", "")).upper() == "FINISHED"
            and info.get("is_stand_by") is not True and info.get("is_active_input") is not False)


def _refusal(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


class RealWorker:
    """Single explicitly reserved port. No receiver I/O under the agent lock."""

    def __init__(self, port, target):
        self.port = port
        self.row = {"session": "s1", "receiver": "cast:" + canonical_cast_uuid(target),
                    "state": "open", "generation": 0}
        self.identity = None
        self.uncertain = False
        self.fenced = False
        self._dispatch = threading.Lock()
        self._receipts = OrderedDict()

    @staticmethod
    def _require_authorized(authorize):
        # In-memory tests do not use the IPC transport. A real connection
        # supplies its kernel-verified peer proof for every dispatch.
        if authorize is None:
            return
        try:
            allowed = authorize() is True
        except Exception:  # noqa: BLE001 - unavailable ownership is not permission
            allowed = False
        if not allowed:
            raise proto.ProtocolError("unauthorized", "Profile core ownership changed.")

    def handle(self, agent, command, args, *, authorize=None):
        if command == "events_since":
            try:
                self._require_authorized(authorize)
            except proto.ProtocolError as exc:
                return _refusal(exc.code, str(exc))
            return {"ok": True, "result": agent.events_since(args["seq"])}
        if not self._dispatch.acquire(blocking=False):
            return _refusal("busy", "Real receiver command is unsettled.")
        try:
            self._require_authorized(authorize)
            return self._handle(agent, command, args, authorize=authorize)
        except proto.ProtocolError as exc:
            return _refusal(exc.code, str(exc))
        finally:
            self._dispatch.release()

    def _handle(self, agent, command, args, *, authorize=None):
        op = args.get("op_id")
        digest = hashlib.sha256(proto.encode({"cmd": command, "args": args})).digest()
        if op in self._receipts:
            previous, reply = self._receipts[op]
            if previous != digest:
                return _refusal("bad_arguments", "Operation ID already belongs to another intent.")
            self._receipts.move_to_end(op)
            return deepcopy(reply)
        try:
            result = self._execute(agent, command, args, authorize=authorize)
            reply = {"ok": True, "result": result}
        except proto.ProtocolError as exc:
            reply = _refusal(exc.code, str(exc))
        except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
            # A failed physical effect must not become a synthetic success or
            # an automatic retry. The unresolved reservation remains durable.
            reply = _refusal("busy", "Real receiver outcome is unverified.")
        if op is not None:
            self._receipts[op] = (digest, deepcopy(reply))
            if len(self._receipts) > RECEIPTS:
                self._receipts.popitem(last=False)
        return deepcopy(reply)

    def _fence(self):
        """Latch off for good once the reservation or target identity is lost."""
        if self.fenced:
            raise proto.ProtocolError("busy", "Real worker was fenced; a replacement must own the target.")
        try:
            self.port._require_reserved_target()
        except PermissionError:
            self.fenced = True
            raise proto.ProtocolError("busy", "Real worker was fenced; a replacement must own the target.") from None

    def _execute(self, agent, command, args, *, authorize=None):
        if command in {"load", "pause", "resume", "stop"} or self.fenced:
            self._fence()
        if self.uncertain:
            raise proto.ProtocolError("busy", "Real worker requires explicit reconciliation.")
        if command == "sessions":
            self._observe(agent)
            return {"sessions": [dict(self.row)], "seq": agent.seq}
        if command == "open":
            if args["receiver"] != self.row["receiver"] or args.get("cfg"):
                raise proto.ProtocolError("bad_arguments", "Worker is reserved for one exact target.")
            self._observe(agent)
            return dict(self.row)
        if command not in {"status", "load", "pause", "resume", "stop"}:
            raise proto.ProtocolError("busy", "Command not qualified on real worker.")
        if args.get("session") != self.row["session"]:
            raise proto.ProtocolError("unknown_session", "No such reserved session.")
        if command == "status":
            self._observe(agent)
            return dict(self.row)
        generation = args.get("expected_generation")
        if type(generation) is not int or generation != self.row["generation"]:
            raise proto.ProtocolError("bad_arguments", "Exact playback generation required.")
        if command == "load":
            return self._load(agent, args, authorize=authorize)
        return self._transport(agent, command, args, authorize=authorize)

    def _observe(self, agent=None):
        if self.row["state"] not in {"playing", "paused"}:
            return
        self._fence()
        info = self._current_info()
        if agent is None or not _finished(info):  # only a caller that can emit settles
            self._readback(info=info)
            return
        self._fence()
        self._end(agent, "finished")

    def _end(self, agent, reason):
        self.row["state"] = "ended"
        self.row.pop("position", None)
        self.row.pop("duration", None)
        self.identity = None
        agent.emit("ended", {"session": "s1", "reason": reason})

    def _current_info(self):
        """One receiver sample, only if it still names exactly our loaded media."""
        info = self.port.external_info()
        if _identity(info, self.row["stream_url"]) != self.identity or self.identity is None:
            raise OSError("Exact receiver media identity unconfirmed")
        return info

    def _readback(self, expected=None, *, info=None):
        if info is None:
            info = self._current_info()
        state = str(info.get("player_state", "")).upper()
        if state not in {"PLAYING", "PAUSED"} or (expected is not None and state != expected):
            raise OSError("Receiver state unconfirmed")
        self.port.observe(info, True)
        samples = (("position", self.port.position()), ("duration", self.port.duration()))
        # The receiver or reservation may have changed during the readback.
        # Do not publish a new observation under a lost reservation.
        self._fence()
        self.row["state"] = state.lower()
        for key, value in samples:
            try:
                valid = type(value) in (float, int) and math.isfinite(value) and value >= 0
            except OverflowError:
                valid = False
            if valid:
                self.row[key] = value
            else:
                self.row.pop(key, None)

    def _load(self, agent, args, *, authorize=None):
        if self.row["state"] in {"playing", "paused"}:
            # A natural finish nobody has polled yet; anything else keeps the refusal below.
            with suppress(OSError):
                self._observe(agent)
        if self.row["state"] not in {"open", "ended"}:
            raise proto.ProtocolError("busy", "Explicit confirmed STOP required before replacement.")
        media = Path(args["media"])
        start = args.get("start", 0.0)
        if (type(start) not in (int, float) or not math.isfinite(start) or start < 0
                or not media.is_absolute() or not media.is_file() or args.get("options")):
            raise proto.ProtocolError("bad_arguments", "Only local files and explicit start are qualified.")
        self._require_authorized(authorize)
        self.uncertain = True
        if self.port.load(str(media), start) is not True:
            raise OSError("LOAD unconfirmed")
        # Read the actual engine's confirmed LOAD, never its optimistic clock.
        session = self.port._session
        state = getattr(session, "state", None)
        url = getattr(state, "stream_url", None)
        info = getattr(session, "receiver_ready_info", None)
        if (getattr(state, "mode", None) != "transcode" or not isinstance(url, str)
                or not url.startswith("http://") or _identity(info, url) is None
                or info.get("player_state") not in {"PLAYING", "PAUSED"}):
            raise OSError("Real HLS LOAD identity unconfirmed")
        self.identity = _identity(info, url)
        self.row = {"session": self.row["session"], "receiver": self.row["receiver"],
                    "generation": self.row["generation"] + 1,
                    "stream_url": url, "state": info["player_state"].lower()}
        self._fence()
        self._readback()  # a LOAD confirmation never settles as a finish
        self.uncertain = False
        agent.emit("loaded", {"session": "s1", "generation": self.row["generation"],
                              "stream_url": url})
        return {"generation": self.row["generation"], "stream_url": url}

    def _await(self, verify):
        deadline = time.monotonic() + CONFIRM_SECONDS
        pause = threading.Event()
        while True:
            try:
                verify()
                return
            except OSError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                pause.wait(min(0.05, remaining))

    def _transport(self, agent, command, args, *, authorize=None):
        if command == "stop" and args.get("send_stop") is not True:
            raise proto.ProtocolError("bad_arguments", "Only explicit STOP is qualified.")
        if self.row["state"] not in {"playing", "paused"}:
            raise proto.ProtocolError("bad_arguments", "No confirmed live receiver media.")
        self._observe(agent)
        if self.row["state"] == "ended":
            raise proto.ProtocolError("bad_arguments", "No confirmed live receiver media.")
        self._require_authorized(authorize)
        self.uncertain = True
        if getattr(self.port, command)() is not True:
            raise OSError("Receiver command unconfirmed")
        if command == "stop":
            def stopped():
                info = self.port.external_info()
                if not isinstance(info, dict) or info.get("player_state") != "IDLE":
                    raise OSError("STOP unconfirmed")
            self._await(stopped)
            self._fence()
            self._end(agent, "stopped")
        else:
            expected = "PAUSED" if command == "pause" else "PLAYING"
            self._await(lambda: self._readback(expected))
            agent.emit("paused" if command == "pause" else "resumed", {"session": "s1"})
        self.uncertain = False
        return dict(self.row)


def create_worker(target: str, address: str) -> RealWorker:
    """Reserve before importing the actual engine; no test-context LAN access."""
    if os.environ.get(REAL_FLAG) != "1":
        raise PermissionError("Real Cast worker requires explicit experimental opt-in")
    target = canonical_cast_uuid(target)
    host, _, port = address.rpartition(":")
    ip = ipaddress.IPv4Address(host)
    if port != "8009" or ip.is_unspecified or ip.is_multicast:
        raise ValueError("Explicit IPv4 Cast endpoint required")
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1" and not ip.is_loopback:
        raise PermissionError("Test context forbids real receiver access")
    if paths.media_worker_id() is not None or "streamer" in sys.modules or "server" in sys.modules:
        raise PermissionError("Real worker requires a fresh unscoped interpreter")
    claim = reserve_cast_target(target)
    os.environ[paths.MEDIA_WORKER_ENV] = claim.receipt.worker
    from cast_receiver_port import CastReceiverPort
    return RealWorker(CastReceiverPort(address, reservation=claim), target)
