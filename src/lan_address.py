"""Pure LAN-address predicate shared by egress and the mesh core (no sockets, #2142)."""
from __future__ import annotations

import ipaddress

_METADATA = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254", "fd00:ec2::254", "100.100.100.200", "169.254.170.2"))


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
