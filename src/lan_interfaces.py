"""Portable, receiver-aware LAN address selection without invoking OS shells.

Installed SmoothCast uses psutil to enumerate IPv4 interfaces on Linux, macOS
and Windows. Source-only CI may not install app dependencies; in that case
getaddrinfo provides a safe, albeit less complete, fallback.
"""
from __future__ import annotations

import ipaddress
import socket
from collections.abc import Mapping

import network_scoring

psutil = _UNSET = object()   # imported on first use: ~25 ms we keep off the startup path (#463)


SETTING = "network_interface"


def configured_interface(path=None) -> str | None:
    """Adapter name the user pinned in config.json, or None; never raises (#210)."""
    import config_read
    try:
        if path is None:
            import paths
            path = paths.config_dir() / "config.json"
    except (OSError, ValueError, RuntimeError):
        return None
    raw = config_read.read_config(path)  # bounded, BOM-tolerant, never raises (#5759)
    value = raw.get(SETTING) if isinstance(raw, dict) else None
    return value.strip() if isinstance(value, str) and 0 < len(value.strip()) <= 64 else None


def _load_psutil():
    global psutil
    if psutil is _UNSET:
        try:
            import psutil as module
        except ImportError:  # CI source tests can run without installed runtime deps.
            module = None
        psutil = module
    return psutil


def _private_address(text: object) -> ipaddress.IPv4Address | None:
    try:
        ip = ipaddress.IPv4Address(str(text))
    except ipaddress.AddressValueError:
        return None
    if not ip.is_private or ip.is_loopback or ip.is_link_local or (
        ip.is_unspecified or ip.is_multicast or ip.is_reserved
    ):
        return None
    return ip


def _netmask_match(
    source: ipaddress.IPv4Address, mask: object, receiver: ipaddress.IPv4Address | None,
) -> int:
    """Return matching prefix length; minus one if unknown or not in subnet."""
    if receiver is None or not mask:
        return -1
    try:
        network = ipaddress.IPv4Network(f"{source}/{mask}", strict=False)
        return network.prefixlen if receiver in network else -1
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError):
        return -1


def select_private_lan_ip(
    receiver: str | None = None, *, interface_addrs=None,
    interface_stats=None, hostname_lookup=None, preferred_interface: str | None = None,
) -> str | None:
    """Prefer a live receiver-subnet interface, then a non-virtual private IP.

    No packets are transmitted, and no executable is launched. Injected
    interface functions support deterministic tests; errors fail closed.
    """
    try:
        target = ipaddress.IPv4Address(receiver) if receiver else None
    except ipaddress.AddressValueError:
        target = None
    if interface_addrs is None or interface_stats is None:
        if preferred_interface is None:  # only on real enumeration; tests inject
            preferred_interface = configured_interface()
        ps = _load_psutil()
        if interface_addrs is None:
            interface_addrs = ps.net_if_addrs if ps else lambda: {}
        if interface_stats is None:
            interface_stats = ps.net_if_stats if ps else lambda: {}
    if hostname_lookup is None:
        hostname_lookup = socket.getaddrinfo

    try:
        interfaces = interface_addrs()
        states = interface_stats()
    except (OSError, RuntimeError, ValueError):
        interfaces, states = {}, {}
    if not isinstance(interfaces, Mapping):
        interfaces = {}
    if not isinstance(states, Mapping):
        states = {}

    candidates: list[tuple[int, network_scoring.Candidate]] = []
    for name, addresses in interfaces.items():
        state = states.get(name)
        if state is not None and not getattr(state, "isup", False):
            continue
        for record in addresses:
            if getattr(record, "family", None) != socket.AF_INET:
                continue
            ip = _private_address(getattr(record, "address", ""))
            if ip is None:
                continue
            prefix = _netmask_match(ip, getattr(record, "netmask", None), target)
            candidates.append((prefix, network_scoring.Candidate(str(name), str(ip))))
    if candidates:
        # Preserve receiver-subnet precedence, then use the shared interface
        # scorer so VPN and virtual adapters lose ties even when their names
        # are outside the older prefix list.
        best_prefix = max(prefix for prefix, _candidate in candidates)
        pool = [candidate for prefix, candidate in candidates if prefix == best_prefix]
        selected = network_scoring.best(pool, preferred=preferred_interface)
        return selected.address if selected is not None else None

    # Last resort if psutil is unavailable or the OS interface call failed:
    # host DNS can expose multiple addresses but cannot prove subnet masks.
    try:
        results = hostname_lookup(socket.gethostname(), None, family=socket.AF_INET)
    except (OSError, ValueError):
        return None
    resolved = sorted({
        str(ip) for item in results
        if len(item) >= 5 and (ip := _private_address(item[4][0])) is not None
    })
    return resolved[0] if resolved else None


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


def owns_live_peer_address(client: str, *, interface_addrs=None, interface_stats=None) -> bool:
    """Authenticate an exact OS-enumerated live interface address, not a hostname.

    The caller supplies the accepted TCP socket's peer, never an HTTP header.
    Missing psutil, a down/unknown interface, or enumeration failure is denial.
    No stale cache, DNS lookup, packet or subprocess is involved.
    """
    peer = _host_peer_ip(client)
    if peer is None:
        return False
    if interface_addrs is None or interface_stats is None:
        ps = _load_psutil()
        if ps is None:
            return False
        interface_addrs = interface_addrs or ps.net_if_addrs
        interface_stats = interface_stats or ps.net_if_stats
    try:
        interfaces, states = interface_addrs(), interface_stats()
    except (OSError, RuntimeError, ValueError):
        return False
    if not isinstance(interfaces, Mapping) or not isinstance(states, Mapping):
        return False
    return any(
        _host_peer_ip(getattr(row, "address", "")) == peer
        for name, rows in interfaces.items()
        if getattr(states.get(name), "isup", False)
        for row in rows
        if getattr(row, "family", None) in (socket.AF_INET, socket.AF_INET6)
    )
