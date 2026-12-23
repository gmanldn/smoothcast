"""Serve the same room on this computer's loopback addresses (#4075).

The daemon binds its room server to the private LAN address only, so
``http://localhost:PORT`` used to refuse the connection or reach another
program. ``open_mirrors`` adds listeners on ``127.0.0.1`` and ``::1`` at the
room's port that hand every accepted connection to the room server itself: one
handler, one set of sessions, PIN, uploads, status and event streams.

A loopback port held by another program is never taken over: that address is
skipped, and the caller gets one plain notice naming the LAN address to open.
"""
from __future__ import annotations

import errno
import ipaddress
import socket
import socketserver
import sys

import task_runtime

LOOPBACK_ADDRESSES = ("127.0.0.1", "::1")
# Windows reports a held port as WSAEACCES or WSAEADDRINUSE (same set as portal.bind_room_server).
_WINDOWS_PORT_TAKEN = frozenset({10013, 10048})
# No such address on this machine (IPv6 switched off): nothing to serve, nothing to say.
_UNAVAILABLE = frozenset({errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT,
                          getattr(errno, "EPROTONOSUPPORT", -1)})


class LoopbackMirror(socketserver.TCPServer):
    """A listening socket whose connections are served by *room* (a ``_PortalHTTPServer``)."""

    # Windows SO_REUSEADDR lets a second socket take over a bound port: never there.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address: tuple[str, int], room) -> None:
        self.room = room
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.request_queue_size = room.request_queue_size
        super().__init__(address, None)

    def process_request(self, request, client_address) -> None:
        # The room admits, threads and handles it exactly like a LAN connection.
        self.room.process_request(request, client_address)

    def handle_error(self, request, client_address) -> None:
        self.room.handle_error(request, client_address)


def _port_taken(exc: OSError) -> bool:
    return exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in _WINDOWS_PORT_TAKEN


def open_mirrors(room, *, addresses=LOOPBACK_ADDRESSES,
                 factory=LoopbackMirror) -> tuple[list[LoopbackMirror], str | None]:
    """Bind loopback mirrors for *room*; return them and a notice when localhost is taken.

    The room's own address is skipped. Only loopback addresses are ever bound here.
    """
    bound_host, port = str(room.server_address[0]), int(room.server_address[1])
    mirrors: list[LoopbackMirror] = []
    taken: list[str] = []
    denied: list[str] = []
    for host in addresses:
        if not ipaddress.ip_address(host).is_loopback:
            raise ValueError(f"not a loopback address: {host}")
        if host == bound_host:
            continue
        try:
            mirrors.append(factory((host, port), room))
        except OSError as exc:
            if _port_taken(exc):
                taken.append(host)
            elif exc.errno in (errno.EACCES, errno.EPERM):
                # A privileged node port (666) the LAN helper opened; it never serves loopback.
                denied.append(host)
            elif exc.errno not in _UNAVAILABLE:
                import error_log
                error_log.log(f"Could not serve the room on {host}:{port}: "
                              f"{type(exc).__name__}, errno={exc.errno}")
    if not taken and not denied:
        return mirrors, None
    shown = f"[{bound_host}]" if ":" in bound_host else bound_host
    reason = ("is in use by another program" if taken
              else "is a privileged port SmoothCast cannot open on this computer's loopback")
    return mirrors, f"localhost:{port} {reason}; open http://{shown}:{port}/ instead"


def close_mirrors(mirrors) -> None:
    """Stop every mirror at once: each ``shutdown`` waits out its serve loop's poll."""
    stopped = [task_runtime.alongside("loopback-close", mirror.shutdown) for mirror in mirrors]
    try:
        for wait in stopped:
            wait()
    finally:
        for mirror in mirrors:
            mirror.server_close()
