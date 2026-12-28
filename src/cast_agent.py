"""Isolated cast agent process, fake default and explicit experimental real worker (#8288).

Design: ``docs/CAST_AGENT.md`` sections 2-5; wire contract: ``cast_agent_protocol``.
Not launched by anything yet: ``python -m cast_agent`` refuses to serve unless
``SMOOTHCAST_CAST_AGENT=1``. This slice drives only the in-process ``FakeReceiver``
(receiver spec ``fake:<name>``) by default. Experimental real Cast worker uses a
separate explicit flag, a durable reservation and isolated HLS state; no production wiring.

Transport: ``local_api_transport.LocalApiServer`` (private 0700 dir, 0600 socket,
``<socket>.lock`` singleton, peer-uid check, Windows token line) with only the
per-connection conversation replaced: a connection may carry several request lines, the
first must be ``hello``, and ``subscribe`` turns it into a long-lived event stream.

Owner rulings (#3989, 2026-12-05) this process keeps:
- Sessions belong to the agent, never to a connection: a client disconnect, exit or
  SIGKILL changes nothing. Only ``stop`` (or the agent itself stopping) ends a cast.
- When an item finishes the agent advances its own ``set_up_next`` copy, with or
  without a connected daemon, and reports ``advanced``.
- ``drain``/``exit_when_idle`` refuse new ``open``/``load`` with ``draining`` and never
  stop a live session; self-advance continues while draining (playback is never cut).
  ``exit_when_idle`` exits 0 once no session is playing or paused.

Bounds: 8 clients, 2 live sessions (+2 ended kept for ``status``), op_id replay cache
256, event ring and per-subscriber queue ``EVENT_RING`` (overflow -> ``resync``),
latest-wins ``sample`` per session, journal 1 MiB with one rotation.
"""
from __future__ import annotations

import argparse
from collections import OrderedDict, deque
from copy import deepcopy
import hashlib
import hmac
import os
from pathlib import Path
import select
import signal
import socket
import struct
import sys
import threading
import time

import cast_agent_protocol as proto
from cast_real_worker import RealWorker, create_worker
from cast_owner_auth import is_profile_core_owner
import ipc_platform
import local_api_transport
from local_api_transport import AlreadyRunning, peer_uid
import paths
import process_identity
import store
import version

FLAG_ENV = "SMOOTHCAST_CAST_AGENT"
SOCKET_NAME = "agent.sock"
AGENT_SERVICE = "cast-agent"  # ``prepare`` for this service is refused while live
MAX_CLIENTS = 8
MAX_LIVE_SESSIONS = 2  # docs/CAST_AGENT.md Q6 default
MAX_ENDED_SESSIONS = 2
OP_CACHE = 256
MAX_HANDOFFS = 16
JOURNAL_MAX_BYTES = 1024 * 1024
REPLY_BUDGET = proto.MAX_MESSAGE_BYTES - 4096  # ``events_since`` page size
TICK_S = 0.05
SAMPLE_S = 1.0
HEARTBEAT_S = 1.0
READY_TTL_S = 30.0
FAKE_DEFAULT_DURATION = 600.0
EXIT_FLAG_OFF = 3
EXIT_ALREADY_RUNNING = 4
LIVE = ("playing", "paused")


class FakeReceiver:
    """Deterministic stand-in for a receiver; ``calls`` records what it was told."""

    def __init__(self, name: str, *, rate: float = 1.0) -> None:
        self.name = name
        self.rate = rate
        self.calls: deque[str] = deque(maxlen=64)
        self.media: str | None = None
        self.state = "idle"
        self.duration = FAKE_DEFAULT_DURATION
        self.delivered: float | None = None  # media seconds the endpoint has served; None = all
        self.volume = 1.0
        self.muted = False
        self._base = 0.0
        self._since = 0.0

    def position(self, now: float) -> float:
        pos = self._base + ((now - self._since) * self.rate if self.state == "playing" else 0.0)
        return min(max(pos, 0.0), self.duration)

    def buffered_ahead(self, now: float) -> float:
        """Contiguous playable seconds past the position: bounded by what was delivered."""
        edge = self.duration if self.delivered is None else min(self.delivered, self.duration)
        return max(edge - self.position(now), 0.0)

    def load(self, media: str, start: float, duration: float, now: float,
             delivered: float | None = None) -> None:
        self.calls.append("load")
        self.delivered = delivered
        self.media, self.duration, self.state = media, duration, "playing"
        self._base, self._since = min(max(start, 0.0), duration), now

    def pause(self, now: float) -> None:
        self.calls.append("pause")
        self._base, self._since, self.state = self.position(now), now, "paused"

    def resume(self, now: float) -> None:
        self.calls.append("resume")
        self._since, self.state = now, "playing"

    def seek(self, position: float, now: float) -> None:
        self.calls.append("seek")
        self._base, self._since = min(max(position, 0.0), self.duration), now

    def stop(self) -> None:
        self.calls.append("stop")
        self.state = "idle"

    def finish(self, now: float) -> None:  # end of media: the receiver goes idle by itself
        self._base, self._since, self.state = self.duration, now, "idle"


class Session:
    def __init__(self, sid: str, receiver: str, fake: FakeReceiver) -> None:
        self.id = sid
        self.receiver = receiver
        self.fake = fake
        self.state = "open"  # open -> playing/paused -> ended
        self.generation = 0
        self.stream_url: str | None = None
        self.item_id: str | None = None
        self.up_next: dict | None = None
        self.ended_reason: str | None = None


class Journal:
    """Append-only JSON-lines record of state events, capped with one rotation."""

    def __init__(self, path: Path | None, max_bytes: int = JOURNAL_MAX_BYTES) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.errors = 0

    def append(self, line: bytes) -> None:
        if self.path is None:
            return
        try:
            size = self.path.stat().st_size if self.path.exists() else 0
            if size + len(line) > self.max_bytes:
                store.move_file(self.path, self.path.with_name(self.path.name + ".1"))
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                         | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0o600)
            try:
                start, view = os.fstat(fd).st_size, memoryview(line)
                try:
                    while view:  # a short write (full disk) must finish or be undone, never left torn
                        written = os.write(fd, view)
                        if written <= 0:
                            raise OSError("journal write made no progress")
                        view = view[written:]
                except OSError:
                    if len(view) != len(line):
                        try:
                            os.ftruncate(fd, start)  # drop the torn partial record
                        except OSError:
                            pass
                    raise
            finally:
                os.close(fd)
        except OSError:
            self.errors += 1  # never let a full disk stop playback


class Subscriber:
    """Bounded per-subscriber queue: state events in order, samples latest-wins."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.events: deque[dict] = deque()
        self.samples: dict[str, dict] = {}
        self.overflow = False
        self.closed = False

    def push(self, message: dict) -> None:
        with self.cond:
            if message["event"] == "sample":
                self.samples[message["data"]["session"]] = message
            elif len(self.events) >= proto.EVENT_RING:
                self.events.clear()
                self.samples.clear()
                self.overflow = True
            else:
                self.events.append(message)
            self.cond.notify()

    def take(self, timeout: float) -> tuple[list[dict], bool]:
        with self.cond:
            if not (self.events or self.samples or self.overflow or self.closed):
                self.cond.wait(timeout)
            overflow, self.overflow = self.overflow, False
            batch = list(self.events) + list(self.samples.values())
            self.events.clear()
            self.samples.clear()
            return batch, overflow


class Agent:
    """Session state and command semantics; every method is called under ``lock``."""

    def __init__(self, *, journal: Journal | None = None, clock=time.monotonic,
                 real_worker: RealWorker | None = None) -> None:
        self.real_worker = real_worker
        self.lock = threading.RLock()
        self.clock = clock
        self.started_at = time.time()
        self.sessions: OrderedDict[str, Session] = OrderedDict()
        self.ring: deque[dict] = deque(maxlen=proto.EVENT_RING)
        self.dropped_upto = 0  # highest seq evicted from the ring
        self.seq = 0
        self.subscribers: set[Subscriber] = set()
        self.ops: OrderedDict[str, tuple[bytes, dict]] = OrderedDict()
        self.handoffs: OrderedDict[str, dict] = OrderedDict()
        self.journal = journal or Journal(None)
        self.draining = False
        self.exit_requested_at: float | None = None
        self._counter = 0
        self._last_sample = 0.0

    # -- events ----------------------------------------------------------------------

    def emit(self, name: str, data: dict) -> dict:
        with self.lock:
            self.seq += 1
            message = proto.event(name, self.seq, data)
            if name != "sample":
                if len(self.ring) == self.ring.maxlen:
                    self.dropped_upto = self.ring[0]["seq"]
                self.ring.append(message)
                self.journal.append(proto.encode(message))
            for sub in list(self.subscribers):
                sub.push(message)
            return message

    def events_since(self, since: int) -> dict:
        with self.lock:
            out, used, more = [], 0, False
            for message in self.ring:
                if message["seq"] <= since:
                    continue
                size = len(proto.encode(message))
                if used + size > REPLY_BUDGET:
                    more = True
                    break
                out.append(message)
                used += size
            return {"events": out, "seq": self.seq, "more": more,
                    "resync": since < self.dropped_upto}

    # -- snapshots -------------------------------------------------------------------

    def live_count(self) -> int:
        if self.real_worker is not None:
            return 1  # until actual continuity and idle retirement are qualified
        return sum(1 for s in self.sessions.values() if s.state in LIVE)

    def snapshot(self, s: Session, *, detail: bool = False) -> dict:
        now = self.clock()
        snap = {"session": s.id, "receiver": s.receiver, "state": s.state,
                "generation": s.generation, "position": round(s.fake.position(now), 3),
                "duration": s.fake.duration, "helper_pids": {}, "volume": s.fake.volume,
                "muted": s.fake.muted}
        for key, value in (("stream_url", s.stream_url), ("up_next", s.up_next),
                           ("media", s.fake.media), ("item_id", s.item_id),
                           ("ended_reason", s.ended_reason)):
            if value is not None:
                snap[key] = value
        if detail:
            snap["receiver_calls"] = list(s.fake.calls)
        return snap

    def hello_result(self) -> dict:
        return {"proto": proto.PROTO_VERSION, "min": proto.MIN_SUPPORTED,
                "max": proto.MAX_SUPPORTED, "build": version.__version__,
                "agent_pid": os.getpid(), "started_at": self.started_at, "seq": self.seq,
                "generation_fence": True}

    # -- commands --------------------------------------------------------------------

    def handle(self, cmd: str, args: dict, *, authorize=None) -> dict:
        """Reply envelope body: ``{"ok": True, "result": ...}`` or ``{"ok": False, "error"}``."""
        if self.real_worker is not None:
            return self.real_worker.handle(self, cmd, args, authorize=authorize)
        with self.lock:
            op_id = args.get("op_id") if cmd in proto.MUTATING else None
            try:
                # Bind a replay key to the exact canonical, validated intent before
                # command execution can change any nested request state.
                intent = (hashlib.sha256(proto.encode({"cmd": cmd, "args": args})).digest()
                          if op_id is not None else b"")
            except proto.ProtocolError as exc:
                return {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
            if op_id is not None and op_id in self.ops:
                previous_intent, previous_reply = self.ops[op_id]
                if previous_intent != intent:
                    return {"ok": False, "error": {"code": "bad_arguments",
                            "message": "Operation ID already belongs to a different command."}}
                self.ops.move_to_end(op_id)
                return deepcopy(previous_reply)
            try:
                if "expected_generation" in args:
                    self._check_generation(args)
                reply = {"ok": True, "result": getattr(self, "_cmd_" + cmd)(args)}
            except proto.ProtocolError as exc:
                reply = {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
            if op_id is not None:
                self.ops[op_id] = (intent, deepcopy(reply))
                while len(self.ops) > OP_CACHE:
                    self.ops.popitem(last=False)
                return deepcopy(reply)
            return reply

    def _session(self, args: dict) -> Session:
        s = self.sessions.get(args["session"])
        if s is None:
            raise proto.ProtocolError("unknown_session", "No such session.")
        return s

    def _check_generation(self, args: dict) -> None:
        generation = args["expected_generation"]
        if type(generation) is not int or generation != self._session(args).generation:
            raise proto.ProtocolError("bad_arguments", "Playback generation changed.")

    def _live(self, args: dict) -> Session:
        s = self._session(args)
        if s.state not in LIVE:
            raise proto.ProtocolError("bad_arguments", "Session is not playing.")
        return s

    def _refuse_if_draining(self) -> None:
        if self.draining:
            raise proto.ProtocolError("draining", "The cast agent is draining for an update.")

    def _cmd_sessions(self, _args: dict) -> dict:
        return {"sessions": [self.snapshot(s) for s in self.sessions.values()], "seq": self.seq}

    def _cmd_status(self, args: dict) -> dict:
        return self.snapshot(self._session(args), detail=True)

    def _cmd_events_since(self, args: dict) -> dict:
        return self.events_since(args["seq"])

    def _cmd_open(self, args: dict) -> dict:
        self._refuse_if_draining()
        spec = args["receiver"]
        kind, _, name = spec.partition(":")
        if kind != "fake" or not name:
            raise proto.ProtocolError("bad_arguments",
                                      "This agent build drives fake receivers only.")
        if any(s.receiver == spec and s.state != "ended" for s in self.sessions.values()):
            raise proto.ProtocolError("busy", "That receiver already has a session.")
        if sum(1 for s in self.sessions.values() if s.state != "ended") >= MAX_LIVE_SESSIONS:
            raise proto.ProtocolError("busy", "Session limit reached.")
        rate = (args.get("cfg") or {}).get("rate", 1.0)
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0.1 <= rate <= 100:
            raise proto.ProtocolError("bad_arguments", "cfg.rate must be 0.1-100.")
        ended = [s.id for s in self.sessions.values() if s.state == "ended"]
        for sid in ended[:max(0, len(ended) - MAX_ENDED_SESSIONS + 1)]:
            del self.sessions[sid]
        self._counter += 1
        sid = f"s{self._counter}"
        self.sessions[sid] = Session(sid, spec, FakeReceiver(name, rate=float(rate)))
        return self.snapshot(self.sessions[sid])

    @staticmethod
    def _duration(options: dict | None) -> float:
        value = (options or {}).get("duration", FAKE_DEFAULT_DURATION)
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not 0 < value <= 7 * 24 * 3600:
            raise proto.ProtocolError("bad_arguments", "options.duration must be positive.")
        return float(value)

    @staticmethod
    def _delivered(options: dict | None) -> float | None:
        value = (options or {}).get("delivered")
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not 0 <= value <= 7 * 24 * 3600:
            raise proto.ProtocolError("bad_arguments", "options.delivered must be non-negative.")
        return float(value)

    def _play(self, s: Session, media: str, start: float, duration: float,
              delivered: float | None = None) -> None:
        s.generation += 1
        s.fake.load(media, start, duration, self.clock(), delivered)
        s.state, s.ended_reason = "playing", None
        s.stream_url = f"fake://{s.fake.name}/g{s.generation}"
        self.emit("loaded", {"session": s.id, "generation": s.generation,
                             "stream_url": s.stream_url})

    def _cmd_load(self, args: dict) -> dict:
        self._refuse_if_draining()
        s = self._session(args)
        if s.state == "ended":  # reuse only while it cannot double up a receiver or the limit
            others = [o for o in self.sessions.values() if o is not s and o.state != "ended"]
            if any(o.receiver == s.receiver for o in others) or len(others) >= MAX_LIVE_SESSIONS:
                raise proto.ProtocolError("busy", "That receiver has a newer session.")
        options = args.get("options")
        self._play(s, args["media"], args.get("start", 0.0), self._duration(options),
                   self._delivered(options))
        s.item_id = None
        return {"generation": s.generation, "stream_url": s.stream_url}

    def _cmd_restart_at(self, args: dict) -> dict:  # watchdog/track change: allowed while draining
        s = self._live(args)
        self._play(s, s.fake.media or "", args["position"], s.fake.duration, s.fake.delivered)
        return {"generation": s.generation, "stream_url": s.stream_url}

    def _cmd_pause(self, args: dict) -> dict:
        s = self._live(args)
        if s.state == "playing":
            s.fake.pause(self.clock())
            s.state = "paused"
            self.emit("paused", {"session": s.id})
        return self.snapshot(s)

    def _cmd_resume(self, args: dict) -> dict:
        s = self._live(args)
        if s.state == "paused":
            s.fake.resume(self.clock())
            s.state = "playing"
            self.emit("resumed", {"session": s.id})
        return self.snapshot(s)

    def _cmd_seek(self, args: dict) -> dict:
        s = self._live(args)
        s.fake.seek(args["position"], self.clock())
        return self.snapshot(s)

    def _cmd_set_volume(self, args: dict) -> dict:
        s = self._session(args)
        s.fake.calls.append("set_volume")
        s.fake.volume = min(max(args["level"], 0.0), 1.0)
        return self.snapshot(s)

    def _cmd_set_muted(self, args: dict) -> dict:
        s = self._session(args)
        s.fake.calls.append("set_muted")
        s.fake.muted = args["muted"]
        return self.snapshot(s)

    def _end(self, s: Session, reason: str, *, send_stop: bool) -> None:
        if send_stop:
            s.fake.stop()
        s.state, s.ended_reason = "ended", reason
        self.emit("ended", {"session": s.id, "reason": reason})

    def _cmd_stop(self, args: dict) -> dict:
        s = self._session(args)
        if s.state != "ended":
            self._end(s, "stopped", send_stop=args["send_stop"])
        return self.snapshot(s)

    def _cmd_close(self, args: dict) -> dict:
        s = self._session(args)
        if s.state in LIVE:
            raise proto.ProtocolError("busy", "Stop the session before closing it.")
        del self.sessions[s.id]
        return {"session": s.id, "closed": True}

    def _cmd_set_up_next(self, args: dict) -> dict:
        s = self._session(args)
        new = args["up_next"]
        current = s.up_next
        # A revision identifies the original queue intent, not the remaining
        # items. Autonomous advance consumes its prefix without changing that
        # revision. A reconnect or evicted operation receipt must never restore
        # the consumed prefix, even with a fresh playback generation fence.
        if current is not None and new["revision"] <= current["revision"]:
            return {"revision": current["revision"], "applied": False}
        s.up_next = deepcopy(new)
        return {"revision": new["revision"], "applied": True}

    def _start_drain(self, deadline) -> dict:
        if not self.draining:
            self.draining = True
            self.emit("draining", {} if deadline is None else {"deadline": deadline})
        return {"draining": True, "live": self.live_count()}

    def _cmd_drain(self, args: dict) -> dict:
        # A deadline is advisory: it never stops a live cast without the user's consent.
        return self._start_drain(args.get("deadline"))

    def _cmd_exit_when_idle(self, _args: dict) -> dict:
        result = self._start_drain(None)
        if self.exit_requested_at is None:
            self.exit_requested_at = self.clock()
        return result

    def _cmd_prepare(self, args: dict) -> dict:
        handoff = args["handoff"]
        self.handoffs[handoff["operation"]] = handoff
        while len(self.handoffs) > MAX_HANDOFFS:
            self.handoffs.popitem(last=False)
        now = self.clock()
        live = [s for s in self.sessions.values() if s.state in LIVE]
        # The agent's sessions do not depend on the daemon or a mesh peer, so it is ready
        # for their bounce; it is never ready to bounce itself while a cast is live.
        ready = not (handoff["service"] == AGENT_SERVICE and live)
        buffered = min((s.fake.buffered_ahead(now) for s in live), default=0.0)
        return {"handoff": handoff, "ready": ready, "sampled_at": now,
                "expires_at": now + READY_TTL_S, "buffered_s": max(buffered, 0.0)}

    def _cmd_handoff_done(self, args: dict) -> dict:
        known = self.handoffs.pop(args["operation"], None) is not None
        return {"operation": args["operation"], "known": known, "seq": self.seq}

    def _cmd_handoff_aborted(self, args: dict) -> dict:  # abort keeps playback running
        return self._cmd_handoff_done(args)

    # -- clock -----------------------------------------------------------------------

    def tick(self) -> None:
        with self.lock:
            now = self.clock()
            for s in list(self.sessions.values()):
                if s.state == "playing" and s.fake.position(now) >= s.fake.duration:
                    self._finish(s, now)
            if now - self._last_sample >= SAMPLE_S:
                self._last_sample = now
                for s in self.sessions.values():
                    if s.state in LIVE:
                        self.emit("sample", {"session": s.id, "state": s.state,
                                             "position": round(s.fake.position(now), 3),
                                             "duration": s.fake.duration})

    def _finish(self, s: Session, now: float) -> None:
        s.fake.finish(now)
        self.emit("finished", {"session": s.id, "generation": s.generation})
        up_next = s.up_next
        items = up_next["items"] if up_next is not None else []
        if up_next is None or not items:
            self._end(s, "finished" if s.up_next is None else "up_next_empty", send_stop=False)
            return
        item = items.pop(0)
        options = item.get("options")
        try:
            duration = self._duration(options)
        except proto.ProtocolError:
            duration = FAKE_DEFAULT_DURATION
        s.item_id = item["item_id"]
        self.emit("advanced", {"session": s.id, "item_id": item["item_id"],
                               "revision": up_next["revision"], "generation": s.generation + 1})
        self._play(s, item["media"], item.get("start", 0.0), duration)

    def should_exit(self) -> bool:
        with self.lock:
            return (self.exit_requested_at is not None and self.live_count() == 0
                    and self.clock() - self.exit_requested_at >= 0.2)

    def shutdown(self) -> None:
        """The agent itself stopping is the one non-``stop`` path that ends a cast."""
        with self.lock:
            for s in self.sessions.values():
                if s.state in LIVE:
                    self._end(s, "agent_stopped", send_stop=True)
            for sub in self.subscribers:
                with sub.cond:
                    sub.closed = True
                    sub.cond.notify()


def _peer_pid(conn: socket.socket) -> int | None:
    if not hasattr(socket, "SO_PEERCRED"):
        return None  # macOS/Windows: start-time check only (UNVERIFIED there)
    try:
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3I"))
        return int(struct.unpack("3I", raw)[0])
    except (OSError, struct.error):
        return None


def _authorised(conn: socket.socket, args: dict) -> bool:
    """The hello names a live same-user process that is the actual peer.

    Slice 4 adds the owner.lock-holder check (daemon wiring); a flock does not name
    its holder, so the daemon will publish its pid/start time beside the lock.
    """
    pid = _peer_pid(conn)
    if pid is not None and pid != args["client_pid"]:
        return False
    started = process_identity.start_time(args["client_pid"])
    return started > 0 and abs(started - args["client_start"]) <= 0.01


class _Lines:
    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self.buf = bytearray()

    def read(self) -> bytes | None:
        """One line; None on EOF/timeout; ``b"\\0"`` marker when oversized."""
        while True:
            end = self.buf.find(b"\n")
            if end >= 0:
                line = bytes(self.buf[:end])
                del self.buf[:end + 1]
                return line if len(line) <= proto.MAX_MESSAGE_BYTES else b"\0"
            if len(self.buf) > proto.MAX_MESSAGE_BYTES:
                return b"\0"
            try:
                chunk = self.conn.recv(65536)
            except OSError:
                return None
            if not chunk:
                return None
            self.buf += chunk


class AgentServer(local_api_transport.LocalApiServer):
    """``LocalApiServer`` with the agent's conversation: hello first, many requests,
    ``subscribe`` streams events. Connections never own sessions."""

    def __init__(self, path, agent: Agent) -> None:
        super().__init__(path, lambda _cmd, _args: None)
        self.agent = agent
        self._clients = 0
        self._clients_lock = threading.Lock()

    def _client(self, conn: socket.socket) -> None:
        with conn:
            if self._stop.is_set() or self._scope.cancelled:
                return
            with self._clients_lock:
                admitted = self._clients < MAX_CLIENTS
                self._clients += admitted
            try:
                if not admitted:
                    self._send(conn, proto.error("busy", "Too many cast agent clients."))
                    return
                self._converse(conn)
            except OSError:
                return
            finally:
                if admitted:
                    with self._clients_lock:
                        self._clients -= 1

    @staticmethod
    def _send(conn: socket.socket, message: dict) -> None:
        try:
            data = proto.encode(message)
        except proto.ProtocolError as exc:
            data = proto.encode(proto.error(exc.code, str(exc), message.get("id")))
        conn.sendall(data)

    def _converse(self, conn: socket.socket) -> None:
        conn.settimeout(local_api_transport.READ_TIMEOUT)
        lines = _Lines(conn)
        if self._token is None:
            if peer_uid(conn) != self._uid:
                return  # foreign peer: drop silently
        else:  # Windows loopback: token line first (UNVERIFIED on a real host)
            token = lines.read()
            if token is None or not hmac.compare_digest(token, self._token.encode("ascii")):
                return
        authed = False
        owner = None
        while not self._stop.is_set():
            raw = lines.read()
            if raw is None:
                return
            if raw == b"\0":
                self._send(conn, proto.error("bad_request", "Message exceeds MAX_MESSAGE_BYTES."))
                return
            try:
                message = proto.decode(raw)
            except proto.ProtocolError as exc:
                self._send(conn, proto.error(exc.code, str(exc)))
                return
            parsed = proto.parse_request(message)
            if isinstance(parsed, dict):
                self._send(conn, parsed)
                if parsed["error"]["code"] in ("bad_request", "unsupported_version"):
                    return
                continue
            cmd, args, rid = parsed
            if cmd == "hello":
                if proto.negotiate(args.get("proto_min", proto.MIN_SUPPORTED),
                                   args["proto_max"]) is None:
                    self._send(conn, proto.error("unsupported_version", "No common version.", rid))
                    return
                if not _authorised(conn, args):
                    self._send(conn, proto.error("unauthorized", "Unknown client.", rid))
                    return
                if self.agent.real_worker is not None:
                    pid = _peer_pid(conn)
                    if (pid is None or pid != args["client_pid"]
                            or not is_profile_core_owner(pid, args["client_start"])):
                        self._send(conn, proto.error("unauthorized", "Profile core ownership unverified.", rid))
                        return
                    owner = (pid, args["client_start"])
                authed = True
                with self.agent.lock:
                    hello = self.agent.hello_result()
                self._send(conn, proto.ok(hello, rid))
                continue
            if not authed:
                self._send(conn, proto.error("unauthorized", "Send hello first.", rid))
                return
            if self.agent.real_worker is not None:
                if owner is None or not is_profile_core_owner(*owner):
                    self._send(conn, proto.error("unauthorized", "Profile core ownership changed.", rid))
                    return
                if cmd == "subscribe":
                    self._send(conn, proto.error("busy", "Use bounded event replay on real worker.", rid))
                    return
            if cmd == "subscribe":
                self._subscribe(conn, args.get("since"), rid)
                return
            # Bind the live ownership check to the authenticated peer, not command arguments.
            authorize = (lambda identity=owner: is_profile_core_owner(*identity)) if owner is not None else None
            reply = self.agent.handle(cmd, args, authorize=authorize)
            self._send(conn, proto.ok(reply["result"], rid) if reply["ok"] else
                       proto.error(reply["error"]["code"], reply["error"]["message"], rid))

    def _subscribe(self, conn: socket.socket, since, rid) -> None:
        sub = Subscriber()
        try:
            # Register at the same sequence as the backlog snapshot. Events
            # produced while the acknowledgement is being sent are queued;
            # neither a slow nor a disconnected client may hold the owner lock.
            with self.agent.lock:
                backlog = self.agent.events_since(since) if since is not None else None
                self.agent.subscribers.add(sub)
                seq = self.agent.seq
            self._send(conn, proto.ok({"seq": seq}, rid))
            if backlog is not None:
                if backlog["resync"] or backlog["more"]:
                    self._send(conn, proto.event("resync", seq))
                else:
                    for message in backlog["events"]:
                        self._send(conn, message)
            conn.settimeout(local_api_transport.READ_TIMEOUT)
            while not self._stop.is_set() and not sub.closed:
                batch, overflow = sub.take(0.5)
                if overflow:
                    self._send(conn, proto.event("resync", self.agent.seq))
                for message in batch:
                    self._send(conn, message)
                readable, _, _ = select.select([conn], [], [], 0)
                if readable and not conn.recv(4096):
                    return  # subscriber went away; its sessions are unaffected
        finally:
            with self.agent.lock:
                self.agent.subscribers.discard(sub)


def default_socket_path() -> Path:
    return ipc_platform.default_endpoint_path().with_name(SOCKET_NAME)


def _write_heartbeat(path: Path, agent: Agent) -> None:
    with agent.lock:
        body = {"pid": os.getpid(), "started_at": agent.started_at, "beat": time.time(),
                "seq": agent.seq, "live": agent.live_count(), "draining": agent.draining}
    try:
        store.replace_bytes(path, proto.encode(body), durable=False, mode=0o600)
    except OSError:
        pass  # the heartbeat is advisory; playback continues


class _StopFlag:
    """``daemon_service.StopFlag`` for the agent, whose import closure must not reach it.

    ``threading.Event.set`` takes a non-reentrant lock: a second signal inside the handler
    blocks the main thread for good (#9136, #9148). This takes no lock.
    """

    _stopped = False

    def set(self) -> None:
        self._stopped = True

    def is_set(self) -> bool:
        return self._stopped

    def wait(self, timeout: float) -> None:
        if not self._stopped:
            time.sleep(timeout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cast_agent", description=__doc__.split("\n")[0])
    parser.add_argument("--socket", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--real-target", help="experimental: discovered Cast UUID")
    parser.add_argument("--real-address", help="experimental: explicit IPv4 Cast endpoint")
    opts = parser.parse_args(argv)
    if os.environ.get(FLAG_ENV) != "1":
        print(f"cast_agent: disabled; set {FLAG_ENV}=1 to run it.", file=sys.stderr)
        return EXIT_FLAG_OFF
    real_worker = None
    if opts.real_target is not None or opts.real_address is not None:
        if not (opts.real_target and opts.real_address and opts.socket and opts.state_dir):
            parser.error("experimental real worker needs target, address, socket and state-dir")
        real_worker = create_worker(opts.real_target, opts.real_address)
    state = opts.state_dir or (paths.state_dir() / "cast-agent")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    agent = Agent(journal=Journal(state / "cast-agent.journal"), real_worker=real_worker)
    server = AgentServer(opts.socket or default_socket_path(), agent)
    try:
        server.start()
    except AlreadyRunning:
        print("cast_agent: another cast agent already runs for this user.", file=sys.stderr)
        return EXIT_ALREADY_RUNNING
    stopping = _StopFlag()  # set from signal handlers: must not lock (#9148)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    heartbeat = state / "cast-agent.heartbeat"
    last_beat = 0.0
    try:
        while not stopping.is_set():
            agent.tick()
            if agent.should_exit():
                break
            now = time.monotonic()
            if now - last_beat >= HEARTBEAT_S:
                last_beat = now
                _write_heartbeat(heartbeat, agent)
            stopping.wait(TICK_S)
    finally:
        agent.shutdown()
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
