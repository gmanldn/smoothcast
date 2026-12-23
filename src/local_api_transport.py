"""Authenticated local transport for the headless core API (#1232). GTK-free.

Newline-delimited JSON over a Unix domain socket. The socket lives in a private
(0700) directory, is chmod 0600, and each connection is rejected unless the peer
uid equals the daemon's uid (SO_PEERCRED / LOCAL_PEERCRED). It never binds a
network interface. Request framing and validation live in ``local_api``.

Windows has no ``getuid``/peer credentials, so there the same server listens on
127.0.0.1 only (OS-chosen port) and publishes ``{port, token, pid}`` to the private endpoint
file at ``path``; each connection must send that token as its first line. The split
lives in ``ipc_platform``; the Windows branch is UNVERIFIED on a real host.

Per-user singleton: ``start`` takes an exclusive ``flock`` on ``<socket>.lock``
before touching the socket path. The kernel drops the lock when its holder dies,
so a socket file left by a crashed core is provably stale and is replaced, while
a second launch against a live core fails with ``AlreadyRunning`` and leaves the
live socket alone. A socket file or PID alone is never trusted as ownership.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import ipc_platform
import local_api
import store
import task_runtime
from local_api_guard import AlreadyRunning, _acquire_lock, peer_uid  # noqa: F401 - AlreadyRunning re-exported

Handler = Callable[[str, dict], Any]
READ_TIMEOUT = 5.0
MAX_CLIENTS = 16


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


def _read_lines(conn: socket.socket, count: int) -> list[bytes] | None:
    """``count`` newline-terminated lines (Windows: token, then request), else None."""
    buf = bytearray()
    while len(buf) <= local_api.MAX_MESSAGE_BYTES + 128:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        buf += chunk
        if buf.count(b"\n") >= count:
            return bytes(buf).split(b"\n")[:count]
    return None


def _read_endpoint(path: str | os.PathLike[str]) -> tuple[int, str]:
    """Port and token published by a Windows-style daemon; ConnectionError if absent or malformed."""
    try:
        data = json.loads(Path(path).read_bytes()[:1024])
        port, token = data["port"], data["token"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ConnectionError("no core endpoint published") from None
    if isinstance(port, bool) or not isinstance(port, int) or not isinstance(token, str) or not token:
        raise ConnectionError("no core endpoint published")
    return port, token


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
        self._uid = ipc_platform.current_user() if allowed_uid is None else allowed_uid
        self._token: str | None = None  # set only on the loopback-TCP (Windows) transport
        self._sock: socket.socket | None = None
        self._lock_fd: int | None = None
        self._owns_path = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._client_slots = threading.BoundedSemaphore(MAX_CLIENTS)
        self._scope = task_runtime.shared().scope()

    def start(self) -> "LocalApiServer":
        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ipc_platform.check_private_dir(parent, self._uid)
        lock_fd = _acquire_lock(self.path.with_name(self.path.name + ".lock"))
        sock: socket.socket | None = None
        try:
            sock = self._bind_tcp() if ipc_platform.is_windows() else self._bind_unix()
            sock.listen(8)
        except BaseException:  # noqa: BLE001 - undo the partial bind and lock, re-raise unchanged
            if sock is not None:
                sock.close()
            if self._owns_path:
                self._unlink_path()
            ipc_platform.release_lock(lock_fd)
            raise
        self._lock_fd = lock_fd
        sock.settimeout(0.2)
        self._sock = sock
        self._scope = task_runtime.shared().scope()
        try:
            self._thread = task_runtime.shared().spawn_daemon(
                "local-api", self._scope, lambda _scope: self._serve(), thread_name="local-api")
            if self._thread is None:
                raise RuntimeError("local API listener worker unavailable")
        except BaseException:  # noqa: BLE001 - close listener state before re-raising
            self.close()
            raise
        return self

    def _bind_unix(self) -> socket.socket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            if self.path.is_socket():
                self.path.unlink()  # we hold the lock, so any old socket is stale
            sock.bind(str(self.path))
            self._owns_path = True
            os.chmod(self.path, 0o600)
        except BaseException:  # noqa: BLE001 - close the unbound socket, then re-raise unchanged
            sock.close()
            raise
        return sock

    def _bind_tcp(self) -> socket.socket:
        """Loopback only, OS-chosen port, token in a private file replacing any stale one."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)  # Windows: no port sharing
            if exclusive is not None:
                sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            sock.bind(("127.0.0.1", 0))
            token = secrets.token_hex(ipc_platform.TOKEN_BYTES)
            payload = {"port": sock.getsockname()[1], "token": token, "pid": os.getpid()}
            self._owns_path = True
            store.replace_bytes(self.path, json.dumps(payload).encode("utf-8"), mode=0o600)
            self._token = token
        except BaseException:  # noqa: BLE001 - close the socket, then re-raise unchanged
            sock.close()
            raise
        return sock

    def close(self) -> None:
        self._stop.set()
        self._scope.cancel()
        sock = self._sock
        if sock is not None:
            # Wake a blocked accept before joining; otherwise every idle
            # daemon bounce can wait for the listener's polling timeout.
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # Some platforms cannot shutdown a listening socket.
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        if sock is not None:
            sock.close()
            self._sock = None
        if self._owns_path:  # never unlink a socket another live core owns
            self._unlink_path()
        if self._lock_fd is not None:
            ipc_platform.release_lock(self._lock_fd)
            self._lock_fd = None

    def _unlink_path(self) -> None:
        self._owns_path = False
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
            if self._stop.is_set():
                conn.close()
                return
            # The listener must never wait for a client slot or spawn an
            # unbounded number of threads. An unadmitted client receives no
            # success and can reconnect after an admitted request finishes.
            if not self._client_slots.acquire(blocking=False):
                conn.close()
                continue
            try:
                # Once accepted, the socket needs a cleanup owner even if
                # cancellation wins before the worker's first instruction.
                worker = task_runtime.shared().spawn_daemon(
                    "local-api-client", self._scope, lambda _scope, c=conn: self._serve_client(c),
                    thread_name="local-api-client", run_after_cancel=True)
            except BaseException:  # noqa: BLE001 - close accepted socket before re-raising
                try:
                    conn.close()
                finally:
                    self._client_slots.release()
                raise
            if worker is None:
                try:
                    conn.close()
                finally:
                    self._client_slots.release()

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            self._client(conn)
        finally:
            self._client_slots.release()

    def _client(self, conn: socket.socket) -> None:
        with conn:
            if self._stop.is_set() or self._scope.cancelled:
                return
            conn.settimeout(READ_TIMEOUT)
            if self._token is None and peer_uid(conn) != self._uid:
                return  # unknown or foreign peer: drop silently, no information leak
            try:
                if self._token is None:
                    raw = _read_line(conn)
                else:
                    lines = _read_lines(conn, 2)
                    if lines is None or not hmac.compare_digest(lines[0], self._token.encode("ascii")):
                        return  # no or wrong token: drop silently
                    raw = lines[1]
                if self._stop.is_set() or self._scope.cancelled:
                    return
                reply = (local_api.error("bad_request", "Request too large or incomplete.")
                         if raw is None else handle_line(raw, self._handler))
                conn.sendall(_encode(reply))
            except OSError:
                return


def request(path: str | os.PathLike[str], command: str, args: dict | None = None,
            request_id: int | str = 1, timeout: float = READ_TIMEOUT) -> dict:
    """Minimal client used by tests, the CLI and the web gateway."""
    message = {"v": local_api.API_VERSION, "id": request_id, "cmd": command, "args": args or {}}
    payload = json.dumps(message).encode("utf-8") + b"\n"
    if ipc_platform.is_windows():
        port, token = _read_endpoint(path)
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(token.encode("ascii") + b"\n" + payload)
            data = _read_line(sock)
    else:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(path))
            sock.sendall(payload)
            data = _read_line(sock)
    if data is None:
        raise ConnectionError("no reply from core")
    return json.loads(data.decode("utf-8"))
