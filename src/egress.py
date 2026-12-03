"""One URL-level egress policy for user-directed fetches (#2890, part of #702).

Model: a destination is allowed only if its scheme is in ``schemes``, the URL
carries no userinfo, the port is explicit-or-default and in range, and EVERY
address the host resolves to is permitted. Classes of address:

* public (``link_egress.is_public_address``) - allowed unless ``allow_public=False`` (LAN-only fetchers);
* cloud metadata (169.254.169.254, fd00:ec2::254, 100.100.100.200, and their
  IPv4-mapped forms) - never allowed, not even with ``allow_lan``;
* loopback - only with ``allow_loopback``;
* private, link-local, ULA - only with ``allow_lan``;
* everything else (multicast, reserved, unspecified, NAT64/6to4/Teredo
  wrappers) - never allowed.

Hostnames need an injected ``resolver`` (``socket.getaddrinfo`` shape); with
none, only IP literals pass, so nothing can be rebound. Callers must connect to
``Target.addresses`` (already checked), not re-resolve. ``check_redirect``
re-applies the same policy to each hop. GTK-free; stdlib only.
"""
from __future__ import annotations

from collections.abc import Callable
import ipaddress
import socket
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

from link_egress import EgressDenied, is_public_address

MAX_REDIRECTS = 5
_METADATA = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254", "fd00:ec2::254", "100.100.100.200", "169.254.170.2"))


class Target(NamedTuple):
    scheme: str
    host: str
    port: int
    addresses: tuple[str, ...]


_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def _unwrap(text: str):
    """Parse *text* (zone id dropped); an IPv4-mapped IPv6 address becomes its IPv4. None if unparsable."""
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def is_wrapper_or_metadata(ip) -> bool:
    """Cloud metadata endpoints and NAT64 / 6to4 / Teredo wrappers: never a legitimate LAN peer."""
    if ip in _METADATA:
        return True
    return isinstance(ip, ipaddress.IPv6Address) and bool(
        ip.sixtofour or ip.teredo or any(ip in net for net in _NAT64))


def is_lan_address(value: object, *, ipv6: bool = True) -> bool:
    """Shared LAN predicate: loopback, link-local and private (RFC 1918 / ULA) literals only.

    Always False for metadata/wrapper addresses, unspecified, multicast, non-literals and
    non-strings. ``ipv6=False`` accepts dotted IPv4 only (the mesh wire format).
    """
    if not isinstance(value, str):
        return False
    ip = _unwrap(value)
    if ip is None or (not ipv6 and (ip.version != 4 or ":" in value)):
        return False
    if is_wrapper_or_metadata(ip) or ip.is_unspecified or ip.is_multicast:
        return False
    return bool(ip.is_loopback or ip.is_link_local or ip.is_private)


_RFC1918 = tuple(ipaddress.ip_network(b) for b in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def is_rfc1918(value: object) -> bool:
    """Strict dotted-IPv4 RFC 1918 literal (no loopback, link-local, IPv6 or names); the native-peer rule."""
    if not isinstance(value, str):
        return False
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return any(ip in net for net in _RFC1918)


def _address_ok(text: str, allow_lan: bool, allow_loopback: bool, allow_public: bool) -> bool:
    ip = _unwrap(text)
    if ip is None or is_wrapper_or_metadata(ip):
        return False
    if is_public_address(str(ip)):
        return allow_public
    if ip.is_loopback:
        return allow_loopback
    return allow_lan and (ip.is_private or ip.is_link_local) and not (
        ip.is_multicast or ip.is_unspecified or ip.is_reserved)


def check_url(url: object, *, schemes: tuple[str, ...] = ("https",), allow_lan: bool = False,
              allow_loopback: bool = False, allow_public: bool = True, resolver: Callable | None = None,
              ports: frozenset[int] | None = None) -> Target:
    """Validate *url* against the policy; return the checked target or raise EgressDenied."""
    if not isinstance(url, str) or not url or len(url) > 2048 or any(
            ord(c) < 33 or ord(c) == 127 or c == "\\" for c in url):
        raise EgressDenied("invalid url")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise EgressDenied("invalid url") from None
    if parts.scheme not in schemes:
        raise EgressDenied("scheme not allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise EgressDenied("credentials in url not allowed")
    if not host or port == 0:
        raise EgressDenied("invalid url")
    port = port or (443 if parts.scheme == "https" else 80)
    if ports is not None and port not in ports:
        raise EgressDenied("port not allowed")
    try:
        ipaddress.ip_address(host.split("%")[0])
        found = [host]
    except ValueError:
        if resolver is None:
            raise EgressDenied("host names are not allowed") from None
        try:
            found = [ai[4][0] for ai in resolver(host, port, type=socket.SOCK_STREAM)]
        except (OSError, ValueError):
            raise EgressDenied("name did not resolve") from None
    if not found or not all(_address_ok(a, allow_lan, allow_loopback, allow_public) for a in found):
        raise EgressDenied("destination address not allowed")
    return Target(parts.scheme, host, port, tuple(found))


def check_redirect(base: str, location: object, hop: int, **policy) -> Target:
    """Policy check for a redirect hop (``hop`` counts from 1); relative Locations resolve against *base*."""
    if hop > MAX_REDIRECTS:
        raise EgressDenied("too many redirects")
    if not isinstance(location, str) or not location:
        raise EgressDenied("invalid redirect")
    return check_url(urljoin(base, location), **policy)
