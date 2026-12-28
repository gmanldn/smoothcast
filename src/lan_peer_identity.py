"""Exact live-interface host identity; no DNS or receiver route scoring."""
from __future__ import annotations

from collections.abc import Mapping
import ipaddress
import socket


def _host_peer_ip(value: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Canonical address for exact host identity, never a subnet or DNS guess."""
    try:
        ip = ipaddress.ip_address(str(value))
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # IPv6 link-local scope is not available in the peer string on all platforms.
    # Never infer ownership of an ambiguous scoped address.
    if ip.is_unspecified or ip.is_multicast or ip.is_loopback or (
        isinstance(ip, ipaddress.IPv6Address) and (ip.is_link_local or ip.scope_id)
    ):
        return None
    return ip


def owns_live_peer_address(client: str, *, load_psutil, interface_addrs=None,
                           interface_stats=None) -> bool:
    """Authenticate an exact OS-enumerated live interface address, not a hostname.

    The caller supplies the accepted TCP socket's peer, never an HTTP header.
    Missing psutil, a down/unknown interface, or enumeration failure is denial.
    No stale cache, DNS lookup, packet or subprocess is involved.
    """
    peer = _host_peer_ip(client)
    if peer is None:
        return False
    if interface_addrs is None or interface_stats is None:
        ps = load_psutil()
        if ps is None:
            return False
        interface_addrs = interface_addrs or ps.net_if_addrs
        interface_stats = interface_stats or ps.net_if_stats
    try:
        interfaces, states = interface_addrs(), interface_stats()
    except (OSError, RuntimeError, TypeError, ValueError):
        return False
    if not isinstance(interfaces, Mapping) or not isinstance(states, Mapping):
        return False
    return any(
        _host_peer_ip(getattr(row, "address", "")) == peer
        for name, rows in interfaces.items()
        if getattr(states.get(name), "isup", False) is True
        and isinstance(rows, (list, tuple))
        for row in rows
        if getattr(row, "family", None) in (socket.AF_INET, socket.AF_INET6)
    )
