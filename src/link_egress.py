"""Public-only egress for isolated link downloads (#588).

``is_public_address`` is the single policy: only routable, unicast, public
addresses pass. It rejects loopback, private, link-local (incl. the cloud
metadata address 169.254.169.254), CGNAT, ULA, multicast, reserved,
unspecified, deprecated site-local fec0::/10, IPv4-mapped/compatible IPv6 wrappers of any of those, NAT64,
6to4 and Teredo (which can smuggle a private IPv4), for IPv4 and IPv6.

``EgressProxy`` enforces it on the wire: an HTTP ``CONNECT``-only proxy that
resolves the name itself, requires EVERY answer to be public (a mixed answer
is a rebinding attempt), then connects to the already-checked IP, so a second
lookup can never swap in a private address. The connection itself leaves out this
computer's own addresses and the IPv6 networks it is directly part of, as the
system knows them at that moment. Each new connection, including one
following a redirect, is checked again. Ports, concurrency, per-tunnel bytes,
idle time and total time are bounded. No inbound port is ever opened (the proxy
listens on a private UNIX socket). GTK-free; stdlib only.
"""
from __future__ import annotations

from collections.abc import Callable
import ipaddress
import os
from pathlib import Path
import select
import socket
import sys
import threading
import time

import task_runtime

ALLOWED_PORTS = frozenset({80, 443})
MAX_TUNNELS = 16
MAX_TUNNEL_BYTES = 2 * 1024**3
IDLE_SECONDS = 60.0
TOTAL_SECONDS = 1800.0
CONNECT_SECONDS = 10.0
MAX_HEADER = 8192
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_TEREDO = ipaddress.ip_network("2001::/32")
_SIX_TO_FOUR = ipaddress.ip_network("2002::/16")


def is_public_address(value: object) -> bool:
    try:
        ip = ipaddress.ip_address(value if isinstance(value, str) else "")
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public_address(str(ip.ipv4_mapped))
        if any(ip in net for net in (_NAT64, _NAT64_LOCAL, _TEREDO, _SIX_TO_FOUR)):
            return False
    return bool(ip.is_global and not ip.is_multicast and not ip.is_private
                and not ip.is_loopback and not ip.is_link_local and not ip.is_reserved
                and not ip.is_unspecified and not getattr(ip, "is_site_local", False))


class EgressDenied(PermissionError):
    """The destination is not allowed; nothing was connected."""


def resolve_public(host: str, port: int, resolver: Callable = socket.getaddrinfo) -> list[tuple[int, str]]:
    """All answers for *host*, only if every one is public (else EgressDenied)."""
    if not isinstance(host, str) or not host or len(host) > 253 or any(c in host for c in " \t\r\n/\\@"):
        raise EgressDenied("invalid destination")
    host = host.strip("[]")
    if port not in ALLOWED_PORTS:
        raise EgressDenied("port not allowed")
    try:
        answers = resolver(host, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError) as exc:  # ValueError covers UnicodeError (empty/oversize label)
        raise EgressDenied("name did not resolve") from exc
    out = []
    for family, _kind, _proto, _canon, sockaddr in answers:
        address = sockaddr[0].split("%")[0]
        if not is_public_address(address):
            raise EgressDenied("destination resolves to a non-public address")
        out.append((family, address))
    if not out:
        raise EgressDenied("name did not resolve")
    return out


def _mac_ipv6() -> list[tuple[bytes, int]]:
    """``getifaddrs``: a list of {next, name, flags, address, netmask, ...}; byte 0 of an address is its length."""
    import ctypes
    lib, first = ctypes.CDLL(None, use_errno=True), ctypes.c_void_p()
    lib.freeifaddrs.argtypes, lib.freeifaddrs.restype = [ctypes.c_void_p], None
    if lib.getifaddrs(ctypes.byref(first)):
        raise OSError(ctypes.get_errno(), "getifaddrs")
    found = []
    try:
        entry = first.value
        while entry:
            following, _name, _flags, address, mask = (ctypes.c_void_p * 5).from_address(entry)
            if address and ctypes.string_at(address, 2)[1] == socket.AF_INET6:
                bits = ctypes.string_at(mask, ctypes.string_at(mask, 1)[0])[8:24] if mask else b"\xff" * 16
                found.append((ctypes.string_at(address + 8, 16), int.from_bytes(bits, "big").bit_count()))
            entry = following
    finally:
        lib.freeifaddrs(first)
    return found


def _windows_ipv6() -> list[tuple[bytes, int]]:
    """``GetUnicastIpAddressTable``: a count, then rows of 80 bytes with the address at 8 and its prefix at 60."""
    import ctypes
    api, table = ctypes.WinDLL("iphlpapi"), ctypes.c_void_p()  # type: ignore[attr-defined]
    api.FreeMibTable.argtypes, api.FreeMibTable.restype = [ctypes.c_void_p], None
    failed = api.GetUnicastIpAddressTable(23, ctypes.byref(table))
    if failed == 1168:  # there is none
        return []
    if failed or not table.value:
        raise OSError(failed, "GetUnicastIpAddressTable")
    try:
        rows = ctypes.string_at(table.value + 8, 80 * ctypes.c_uint32.from_address(table.value).value)
    finally:
        api.FreeMibTable(table)
    return [(rows[at + 8:at + 24], rows[at + 60]) for at in range(0, len(rows), 80)]


def _ipv6_addresses() -> list[tuple[bytes, int]]:
    """This computer's own IPv6 addresses now, each with the length of its network's prefix."""
    if sys.platform == "win32":
        return _windows_ipv6()
    if not sys.platform.startswith("linux"):
        return _mac_ipv6()
    with open("/proc/net/if_inet6", encoding="ascii") as listed:
        rows = [line.split() for line in listed]
    return [(bytes.fromhex(row[0]), int(row[2], 16)) for row in rows]


def refuse_nearby(family: int, address: str) -> None:
    """EgressDenied for an address of this computer or of an IPv6 network it is directly part of.

    Asked anew for each connection, so a changed network counts at once. An address given out alone
    (/128) belongs to the usual /64. Where the addresses cannot be read, no IPv6 address is used.
    """
    ip = ipaddress.ip_address(address)
    if family == socket.AF_INET6:
        try:
            near = any(ip in ipaddress.ip_network((own, min(prefix, 64)), strict=False)
                       for own, prefix in _ipv6_addresses())
        except (OSError, ValueError, IndexError, AttributeError) as exc:
            raise EgressDenied("this computer's networks cannot be read") from exc
        if near:
            raise EgressDenied("destination is on this computer's own network")
    with socket.socket(family, socket.SOCK_DGRAM) as route:
        route.connect((address, 443))  # sends nothing; the system picks the address it would call from
        if _same(route):
            raise EgressDenied("destination is this computer")


def _same(sock: socket.socket) -> bool:
    """Whether both ends have one address, which only a connection to this computer has."""
    near, far = (ipaddress.ip_address(name[0].split("%")[0]) for name in (sock.getsockname(), sock.getpeername()))
    return near == far


class EgressProxy:
    def __init__(self, socket_path: str | Path | None, *, resolver: Callable = socket.getaddrinfo,
                 connector: Callable[[int, str, int], socket.socket] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 max_bytes: int = MAX_TUNNEL_BYTES) -> None:
        self.path = str(socket_path or "")
        self._resolver, self._clock, self._max_bytes = resolver, clock, max_bytes
        self._connector = connector or self._connect
        self._slots = threading.BoundedSemaphore(MAX_TUNNELS)
        self._runtime = task_runtime.shared()
        self._scope = self._runtime.scope()
        self.denied = 0
        self.tunnels = 0
        self._server = self._thread = None
        if not self.path:
            return  # the launcher brings each connection itself, to ``serve``
        if os.path.exists(self.path):
            os.unlink(self.path)
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(self.path)
        os.chmod(self.path, 0o600)
        self._server.listen(16)
        self._server.settimeout(0.2)
        self._thread = self._runtime.spawn_daemon("egress-accept", self._scope, self._serve)

    @staticmethod
    def _connect(family: int, address: str, port: int) -> socket.socket:
        refuse_nearby(family, address)
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(CONNECT_SECONDS)
        try:
            sock.connect((address, port))
            if _same(sock):
                raise EgressDenied("destination is this computer")
        except OSError:
            sock.close()
            raise
        return sock

    def close(self) -> None:
        self._scope.cancel()
        if self._thread is not None:
            self._thread.join(2)
        if self._server is None:
            return
        self._server.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def serve(self, client: socket.socket) -> None:
        """One connection from a launcher that has no UNIX socket to offer; returns when it ends."""
        self._handle(client)

    def _serve(self, scope: task_runtime.Scope) -> None:
        while not scope.cancelled:
            try:
                client, _ = self._server.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                return
            if self._runtime.spawn_daemon("egress-conn", self._scope, lambda _s, c=client: self._handle(c)) is None:
                client.close()

    def _reply(self, client: socket.socket, status: str) -> None:
        try:
            client.sendall(f"HTTP/1.1 {status}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n".encode())
        except OSError:
            pass

    def _handle(self, client: socket.socket) -> None:
        client.settimeout(10)
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = client.recv(2048)
                if not chunk or len(data) + len(chunk) > MAX_HEADER:
                    return self._reply(client, "400 Bad Request")
                data += chunk
            head, _, leftover = data.partition(b"\r\n\r\n")
            parts = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
            if len(parts) != 3 or parts[0] != "CONNECT":
                return self._reply(client, "405 Method Not Allowed")
            host, _, port_text = parts[1].rpartition(":")
            if not (port_text.isascii() and port_text.isdigit() and len(port_text) <= 5):
                return self._reply(client, "400 Bad Request")
            try:
                targets = resolve_public(host, int(port_text), self._resolver)
            except EgressDenied:
                self.denied += 1
                return self._reply(client, "403 Forbidden")
            if not self._slots.acquire(blocking=False):
                return self._reply(client, "503 Service Unavailable")
            try:
                upstream, refused = None, False
                for family, address in targets:  # pinned: the IPs we just verified
                    try:
                        upstream = self._connector(family, address, int(port_text))
                        break
                    except EgressDenied:
                        refused = True
                    except OSError:
                        continue
                if upstream is None and refused:
                    self.denied += 1
                    return self._reply(client, "403 Forbidden")
                if upstream is None:
                    return self._reply(client, "502 Bad Gateway")
                with upstream:
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    self.tunnels += 1
                    if leftover:
                        upstream.sendall(leftover)
                    self._pump(client, upstream)
            finally:
                self._slots.release()
        except OSError:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass

    def _pump(self, a: socket.socket, b: socket.socket) -> None:
        start = last = self._clock()
        moved = 0
        a.settimeout(None)
        b.settimeout(None)
        while not self._scope.cancelled:
            now = self._clock()
            if now - last > IDLE_SECONDS or now - start > TOTAL_SECONDS or moved > self._max_bytes:
                return
            ready, _, _ = select.select([a, b], [], [], 1.0)
            for source in ready:
                chunk = source.recv(65536)
                if not chunk:
                    return
                moved += len(chunk)
                (b if source is a else a).sendall(chunk)
                last = self._clock()
