"""SSRF/URL policy for network and live inputs (Refs #8199, parent #8178).

Pure decision: given a locator and already-resolved addresses, allow or deny.
No DNS, sockets or network happen here; the caller resolves hosts and passes
the addresses so every resolved address is checked (anti DNS-rebinding).
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

ALLOWED_SCHEMES = frozenset({"http", "https", "rtsp", "rtp", "udp"})
_DEFAULT_PORTS = {"http": 80, "https": 443, "rtsp": 554}
_MAX_LEN = 2048


@dataclass(frozen=True)
class UrlDecision:
    allowed: bool
    reason: str


def _deny(reason: str) -> UrlDecision:
    return UrlDecision(False, reason)


def _addr_reason(addr: str, allow_private: bool, multicast_ok: bool):
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return "unparseable address"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_multicast:
        return None if multicast_ok else "multicast not permitted for scheme"
    if ip.is_unspecified or ip.is_loopback or ip.is_link_local:
        return "loopback/link-local/unspecified address"
    if ip.is_reserved or not ip.is_global:
        if allow_private and ip.is_private:
            return None
        return "private or reserved address"
    return None


def check_input_url(locator: str, resolved_addrs=(), *, allow_private: bool = False,
                    allowed_ports=None) -> UrlDecision:
    """Decide whether *locator* may be opened; never raises.

    *resolved_addrs* are the caller's DNS results for the host (ignored for
    literal-IP hosts, which are checked directly). Private/LAN targets need
    explicit ``allow_private``; loopback, link-local and metadata ranges are
    always denied.
    """
    text = (locator or "").strip()
    if not text or len(text) > _MAX_LEN or any(c in text for c in "\r\n\0\\ "):
        return _deny("empty, oversized or control characters")
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        return _deny("malformed url")
    if scheme not in ALLOWED_SCHEMES:
        return _deny(f"scheme {scheme!r} not allowed")
    if parts.username is not None or parts.password is not None:
        return _deny("embedded credentials not allowed")
    if not host:
        return _deny("missing host")
    if allowed_ports is not None:
        eff = port if port is not None else _DEFAULT_PORTS.get(scheme)
        if eff is None or eff not in allowed_ports:
            return _deny("port not allowed")
    elif scheme in ("rtp", "udp") and port is None:
        return _deny("explicit port required for live datagram input")
    multicast_ok = scheme in ("rtp", "udp")
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        addrs = [host]
    except ValueError:
        if host.lower().rstrip(".") in ("localhost", "metadata.google.internal") \
                or host.lower().endswith((".localhost", ".internal")):
            return _deny("local hostname")
        addrs = list(resolved_addrs)
        if not addrs:
            return _deny("hostname not resolved")
    for addr in addrs:
        why = _addr_reason(str(addr), allow_private, multicast_ok)
        if why:
            return _deny(why)
    return UrlDecision(True, "ok")
