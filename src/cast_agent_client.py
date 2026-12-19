"""Private cast-agent IPC; observation and explicit instance-bound commands.

No implicit retries, ownership acquisition or production routing. A transport
failure after sending a mutation leaves its physical outcome unknown.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import socket
import stat
import struct
import time

import cast_agent_protocol as proto
import ipc_platform
from local_api_transport import _read_endpoint, peer_uid
import psutil

MAX_SESSIONS = 4  # v1 agent: two open/live and two retained ended sessions
STATES = frozenset({"open", "playing", "paused", "ended"})
SESSION_COMMANDS = frozenset({"open", "load", "pause", "resume", "seek", "set_volume",
                              "set_muted", "restart_at", "stop", "close", "set_up_next"})
_INSTANCE_FIELDS = ("agent_pid", "started_at", "build", "proto")


class AgentUnavailable(ConnectionError):
    """Unknown agent state; never interpret this as an empty session list."""


class AgentCommandRefused(AgentUnavailable):
    """An explicitly correlated refusal, as distinct from an ambiguous transport failure."""

    def __init__(self, code):
        self.code = code
        super().__init__("cast agent refused the request")


def _observation(hello, result, peer_pid=None):
    agent = proto.parse_hello_result(hello)
    if (proto.negotiate(agent["min"], agent["max"]) != proto.PROTO_VERSION
            or agent["proto"] != proto.PROTO_VERSION or agent["agent_pid"] <= 1
            or agent["started_at"] <= 0 or agent["seq"] < 0
            or (peer_pid is not None and peer_pid != agent["agent_pid"])):
        raise AgentUnavailable("cast agent identity or protocol differs")
    if not isinstance(result, dict):
        raise AgentUnavailable("invalid session observation")
    seq, rows = result.get("seq"), result.get("sessions")
    if (type(seq) is not int or seq < agent["seq"] or seq >= 1 << 63
            or not isinstance(rows, list) or len(rows) > MAX_SESSIONS):
        raise AgentUnavailable("incomplete session observation")
    sessions, ids, receivers = [], set(), set()
    for row in rows:
        session = proto.parse_session(row)
        sid, receiver, state = session["session"], session["receiver"], session["state"]
        if (sid in ids or state not in STATES or session["generation"] < 0
                or (state != "ended" and receiver in receivers)):
            raise AgentUnavailable("ambiguous session observation")
        if state in ("playing", "paused") and (not session.get("stream_url") or session["generation"] == 0):
            raise AgentUnavailable("live session identity missing")
        ids.add(sid)
        if state != "ended":
            receivers.add(receiver)
        sessions.append(session)
    return {"agent": agent, "seq": seq, "sessions": sessions}


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise AgentUnavailable("cast agent observation timed out")
    return left


def _exchange(conn, command, args, request_id, deadline):
    conn.settimeout(_remaining(deadline))
    conn.sendall(proto.encode(proto.request(command, args, request_id)))
    buffer = bytearray()
    while len(buffer) < proto.MAX_MESSAGE_BYTES:
        conn.settimeout(_remaining(deadline))
        chunk = conn.recv(min(4096, proto.MAX_MESSAGE_BYTES - len(buffer)))
        if not chunk:
            break
        buffer.extend(chunk)
        if b"\n" in buffer:
            line, tail = buffer.split(b"\n", 1)
            if tail:
                raise AgentUnavailable("unsolicited cast agent data")
            reply = proto.parse_reply(proto.decode(line))
            if type(reply.get("id")) is not int or reply["id"] != request_id:
                raise AgentUnavailable("cast agent mismatched reply")
            if not reply["ok"]:
                raise AgentCommandRefused(reply["error"]["code"])
            return reply["result"]
    raise AgentUnavailable("incomplete or oversized cast agent reply")


def _conversation(path, timeout, action):
    """Authenticate once and run a bounded action on that same connection."""
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not 0 < timeout <= 30):
        raise ValueError("invalid observation timeout")
    deadline = time.monotonic() + timeout
    endpoint = Path(path) if path is not None else ipc_platform.default_endpoint_path().with_name("agent.sock")
    try:
        user = ipc_platform.current_user()
        ipc_platform.check_private_dir(endpoint.parent, user)
        info = endpoint.lstat()
        windows = ipc_platform.is_windows()
        if windows:
            if not stat.S_ISREG(info.st_mode):
                raise AgentUnavailable("invalid agent endpoint")
            port, token = _read_endpoint(endpoint)
            if not 1 <= port <= 65535 or not re.fullmatch(r"[0-9a-f]{64}", token):
                raise AgentUnavailable("invalid agent endpoint")
            conn = socket.create_connection(("127.0.0.1", port), timeout=_remaining(deadline))
        else:
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != user or info.st_mode & 0o077:
                raise AgentUnavailable("agent socket is not private")
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        with conn:
            conn.settimeout(_remaining(deadline))
            pid = None
            if windows:
                conn.sendall(token.encode("ascii") + b"\n")
            else:
                conn.connect(str(endpoint))
                if peer_uid(conn) != user:
                    raise AgentUnavailable("unexpected cast agent peer")
                if hasattr(socket, "SO_PEERCRED"):
                    pid = struct.unpack("3I", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3I")))[0]
            hello = _exchange(conn, "hello", {"proto_min": proto.MIN_SUPPORTED,
                                              "proto_max": proto.MAX_SUPPORTED,
                                              "client_pid": os.getpid(),
                                              "client_start": psutil.Process().create_time()}, 1, deadline)
            # Validate the negotiated identity before requesting sessions.
            _observation(hello, {"seq": proto.parse_hello_result(hello)["seq"], "sessions": []}, pid)
            return action(conn, hello, pid, deadline)
    except AgentUnavailable:
        raise
    except (OSError, ValueError, psutil.Error, struct.error) as exc:
        raise AgentUnavailable("cast agent connection unavailable") from exc


def observe_sessions(path=None, *, timeout=5.0):
    """Read hello + sessions; observation is never ownership or restart permission."""
    def observe(conn, hello, pid, deadline):
        return _observation(hello, _exchange(conn, "sessions", {}, 2, deadline), pid)

    return _conversation(path, timeout, observe)


def _bound_command(conn, hello, deadline, expected, command, args):
    current = proto.parse_hello_result(hello)
    if (any(current[key] != expected[key] for key in _INSTANCE_FIELDS)
            or current["seq"] < expected["seq"]):
        raise AgentUnavailable("cast agent instance changed; reconcile sessions first")
    if "expected_generation" in args and current.get("generation_fence") is not True:
        raise AgentUnavailable("cast agent does not support generation fencing")
    return _exchange(conn, command, args, 2, deadline)


def session_command(command, args, *, expected_agent, path=None, timeout=5.0):
    """Send one explicit session command to the observed agent instance.

    The caller owns the unique operation ID. For generation-fenced mutations,
    include expected_generation; both observed and connected agent must support it. Never
    retry on timeout or fall back to in-process casting. The returned protocol
    result is not independent receiver confirmation. Update/exit commands are
    deliberately excluded; this API is not wired into the live daemon yet.
    """
    if not isinstance(command, str) or command not in SESSION_COMMANDS:
        raise ValueError("not a session command")
    expected = proto.parse_hello_result(expected_agent)
    _observation(expected, {"seq": expected["seq"], "sessions": []})
    if "expected_generation" in args:
        generation = args["expected_generation"]
        if (command == "open" or type(generation) is not int
                or not 0 <= generation < 1 << 63):
            raise ValueError("invalid playback generation")
    _, validated, _ = proto.parse_request(proto.request(command, args), strict=True)
    if "expected_generation" in validated:
        if expected.get("generation_fence") is not True:
            raise AgentUnavailable("cast agent does not support generation fencing")
    proto.encode(proto.request(command, validated, 2))  # bound before connecting

    def dispatch(conn, hello, _pid, deadline):
        return _bound_command(conn, hello, deadline, expected, command, validated)

    return _conversation(path, timeout, dispatch)
