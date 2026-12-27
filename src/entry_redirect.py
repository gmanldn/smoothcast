"""Best-effort port-80 landing redirect, owned by the LAN entry-name lease.

Never elevate privileges, bind a wildcard interface, proxy media or accept a
client-provided redirect target. The real portal still owns authentication.
"""
from __future__ import annotations

import errno
import ipaddress
import socket
import time

import error_log
import lan_guard
import superquiz_name
import task_runtime

MAX_HEADER = 4096
REQUEST_BUDGET = 1.0
ENTRY_PORT = 80
LAN_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


LAST_FAILURE: dict[str, str] = {}   # reason code and operator hint of the latest failed bind
_REPORTED: set[tuple[str, str]] = set()
SETUP_HINT = "see docs/LAN_PORTAL.md (Port 80 on Linux)"


def _fail(bind_ip: str, reason: str, hint: str) -> None:
    """Record why the bare URL is unavailable; log once per (address, reason)."""
    LAST_FAILURE.clear()
    LAST_FAILURE.update(reason=reason, hint=hint)
    if (bind_ip, reason) not in _REPORTED:
        _REPORTED.add((bind_ip, reason))
        error_log.log(f"Port 80 entry unavailable on {bind_ip} ({reason}): {hint}; "
                      "the numeric room URL still works", code=f"entry.port80.{reason}")


def response(header: bytes, peer: str, name: str, port: int) -> bytes:
    """Only redirect a literal GET/HEAD root on the claimed name or ``superquiz.local``."""
    status, location = "400 Bad Request", ""
    if not lan_guard.is_lan_address(peer):
        status = "403 Forbidden"
    else:
        try:
            lines = header.decode("ascii").split("\r\n")
            method, target, protocol = lines[0].split(" ")
            hosts = [line.split(":", 1)[1].strip().lower() for line in lines[1:]
                     if line.lower().startswith("host:")]
            if method in ("GET", "HEAD") and target == "/" and protocol in ("HTTP/1.0", "HTTP/1.1"):
                for known in (name, superquiz_name.NAME):  # fixed names; never echo the client's
                    if hosts in ([known], [f"{known}:{ENTRY_PORT}"]):
                        status = "302 Found"
                        location = f"Location: http://{known}:{port}/\r\n"
        except (UnicodeError, ValueError, IndexError):
            pass  # malformed input receives the fixed 400 response
    return (f"HTTP/1.1 {status}\r\n{location}Content-Length: 0\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n").encode("ascii")


def _handle(conn, peer, name, port):
    deadline = time.monotonic() + REQUEST_BUDGET
    header = bytearray()
    try:
        while b"\r\n\r\n" not in header and len(header) < MAX_HEADER:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            conn.settimeout(remaining)
            part = conn.recv(min(1024, MAX_HEADER - len(header)))
            if not part:
                return
            header.extend(part)
        if b"\r\n\r\n" in header:
            conn.settimeout(0.25)
            conn.sendall(response(bytes(header).split(b"\r\n\r\n", 1)[0], peer, name, port))
    except OSError:
        return  # disconnected or timed-out client


class EntryRedirect:
    def __init__(self, listener, scope, thread):
        self.listener, self.scope, self.thread = listener, scope, thread

    @property
    def active(self):
        return self.thread.is_alive() and not self.scope.cancelled

    def close(self):
        self.scope.cancel()
        self.listener.close()
        self.thread.join(timeout=1.5)


def start(bind_ip: str, name: str, port: int) -> EntryRedirect | None:
    """Bind only the private room interface. Failure leaves the high-port URL intact."""
    try:
        address = ipaddress.IPv4Address(bind_ip)
    except ValueError:
        return None
    if (not any(address in network for network in LAN_NETS)
            or not lan_guard.is_entry_host(name) or ":" in name
            or not 1 <= port <= 65535 or port == ENTRY_PORT):
        return None
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            listener.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        else:
            # Reacquire the lease while completed redirects are in TIME_WAIT.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((bind_ip, ENTRY_PORT))
        listener.listen(8)
        listener.settimeout(0.25)
    except OSError as exc:
        listener.close()
        # A privileged-port denial may be serviced by the narrow Linux
        # provider; a collision is never permission to replace a listener.
        if exc.errno == errno.EADDRINUSE:
            _fail(bind_ip, "in_use", "another program already listens on port 80; it is left alone")
            return None
        if exc.errno not in (errno.EACCES, errno.EPERM) or ENTRY_PORT != 80:
            _fail(bind_ip, "bind_failed", f"bind error {exc.errno}")
            return None
        import lan80_provider
        provided = lan80_provider.bind_private_port80(bind_ip)
        if provided is None:
            if lan80_provider.trusted_helper(lan80_provider.HELPER):
                _fail(bind_ip, "helper_failed", "the installed port-80 helper did not hand over a listener")
            else:
                _fail(bind_ip, "needs_setup", "this user may not bind port 80 and the port-80 helper "
                      f"is not installed ({SETUP_HINT})")
            return None
        listener = provided
        try:
            listener.settimeout(0.25)
        except OSError:
            listener.close()
            return None

    def serve(scope):
        try:
            while not scope.cancelled:
                try:
                    conn, peer = listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if scope.cancelled:
                        break
                    raise
                with conn:
                    _handle(conn, peer[0], name, port)
        finally:
            listener.close()

    runtime = task_runtime.shared()
    scope = runtime.scope()
    try:
        thread = runtime.spawn_daemon("entry-redirect", scope, serve)
    except (OSError, RuntimeError):
        listener.close()
        return None
    if thread is None:
        listener.close()
        return None
    LAST_FAILURE.clear()
    return EntryRedirect(listener, scope, thread)
