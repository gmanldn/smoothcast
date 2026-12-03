"""Authenticated local transport for the headless core API (#1232). GTK-free.

Newline-delimited JSON over a Unix domain socket. The socket lives in a private
(0700) directory, is chmod 0600, and each connection is rejected unless the peer
uid equals the daemon's uid (SO_PEERCRED / LOCAL_PEERCRED). It never binds a
network interface. Request framing and validation live in ``local_api``.
"""
from __future__ import annotations

import json
import os
import socket
import stat
import struct
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import local_api
import task_runtime

Handler = Callable[[str, dict], Any]
READ_TIMEOUT = 5.0


def peer_uid(conn: socket.socket) -> int | None:
    """uid of the connected peer, or None when the platform cannot say."""
    try:
        if hasattr(socket, "SO_PEERCRED"):
            raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            return int(struct.unpack("3i", raw)[1])
        local_peercred = 0x001  # macOS/BSD LOCAL_PEERCRED (struct xucred: version, uid, ...)
        raw = conn.getsockopt(0, local_peercred, 76)
        return int(struct.unpack("=Ii", raw[:8])[1])
    except (OSError, struct.error):
        return None


def _read_line(conn: socket.socket) -> bytes | None:
    """One request line, or None if oversized/closed before a newline."""
    buf = bytearray()
    while len(buf) <= local_api.MAX_MESSAGE_BYTES:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        buf += chunk
        end = buf.find(b"\n")
        if end >= 0:
            return bytes(buf[:end])
    return None


def handle_line(raw: bytes, handler: Handler) -> dict:
    """Validate one request line and dispatch it; never raises."""
    try:
        message = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return local_api.error("bad_request", "Request must be UTF-8 JSON.")
    parsed = local_api.parse_request(message)
    if isinstance(parsed, dict):
        return parsed
    command, args, request_id = parsed
    try:
        return local_api.ok(handler(command, args), request_id)
    except Exception:  # noqa: BLE001 - a handler fault must not kill the daemon
        return local_api.error("internal_error", "Command failed.", request_id)


def _encode(reply: dict) -> bytes:
    """Serialise a reply; an unencodable handler result becomes internal_error (#2412)."""
    try:
        text = json.dumps(reply, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        text = json.dumps(local_api.error("internal_error", "Command failed.", reply.get("id")),
                          separators=(",", ":"))
    return text.encode("utf-8") + b"\n"


class LocalApiServer:
    """Serve ``handler`` on a private Unix socket until ``close``."""

    def __init__(self, path: str | os.PathLike[str], handler: Handler, *,
                 allowed_uid: int | None = None) -> None:
        self.path = Path(path)
        self._handler = handler
        self._uid = os.getuid() if allowed_uid is None else allowed_uid
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._scope = task_runtime.shared().scope()

    def start(self) -> "LocalApiServer":
        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = parent.stat()
        if info.st_uid != self._uid or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise PermissionError("socket directory must be private to the daemon user")
        if self.path.is_socket():
            self.path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(self.path))
            os.chmod(self.path, 0o600)
            sock.listen(8)
        except OSError:
            sock.close()
            raise
        sock.settimeout(0.2)
        self._sock = sock
        self._scope = task_runtime.shared().scope()
        self._thread = task_runtime.shared().spawn_daemon(
            "local-api", self._scope, lambda _scope: self._serve(), thread_name="local-api")
        return self

    def close(self) -> None:
        self._stop.set()
        self._scope.cancel()
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self._sock is not None:
            self._sock.close()
            self._sock = None
        try:
            self.path.unlink()
        except OSError:
            pass

    def _serve(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                # Transient (EMFILE, ENOBUFS, ECONNABORTED): keep serving (#2411).
                self._stop.wait(0.1)
                continue
            if task_runtime.shared().spawn_daemon(
                    "local-api-client", self._scope, lambda _scope, c=conn: self._client(c),
                    thread_name="local-api-client") is None:
                conn.close()

    def _client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(READ_TIMEOUT)
            if peer_uid(conn) != self._uid:
                return  # unknown or foreign peer: drop silently, no information leak
            try:
                raw = _read_line(conn)
                reply = (local_api.error("bad_request", "Request too large or incomplete.")
                         if raw is None else handle_line(raw, self._handler))
                conn.sendall(_encode(reply))
            except OSError:
                return


def request(path: str | os.PathLike[str], command: str, args: dict | None = None,
            request_id: int | str = 1, timeout: float = READ_TIMEOUT) -> dict:
    """Minimal client used by tests, the CLI and the web gateway."""
    message = {"v": local_api.API_VERSION, "id": request_id, "cmd": command, "args": args or {}}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        sock.sendall(json.dumps(message).encode("utf-8") + b"\n")
        data = _read_line(sock)
    if data is None:
        raise ConnectionError("no reply from core")
    return json.loads(data.decode("utf-8"))
