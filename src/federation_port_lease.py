"""Pure pnode TCP 6666 port-lease planner; no sockets, routers, firewalls or real clock.

Adapters (UPnP IGD, PCP/NAT-PMP, firewall) are injected by the caller. This module
only decides: map only when ready, never touch a foreign mapping, only release what
the journal says we own, expire stale leases, and classify reachability honestly.
Never maps another port; unverified without an independent observer.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import enum
import time

PNODE_PORT = 6666
LEASE_SECONDS = 3600
RENEW_FRACTION = 0.5


class Action(enum.Enum):
    NONE = "none"
    CREATE = "create"
    RENEW = "renew"
    REMAP = "remap"
    RELEASE = "release"
    MANUAL = "manual"


class Reach(enum.Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    CGNAT = "cgnat"
    CONFLICT = "conflict"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class Mapping:
    """One external TCP mapping as reported by a gateway adapter."""
    external_port: int
    internal_ip: str
    internal_port: int
    expires_at: float


@dataclass(frozen=True)
class Journal:
    """Mapping we created, keyed to the gateway identity; crash-safe via expires_at."""
    gateway_id: str
    mapping: Mapping


@dataclass(frozen=True)
class Plan:
    action: Action
    reason: str


def is_cgnat(external_ip: str | None) -> bool:
    """RFC 6598 100.64.0.0/10 or RFC 1918 WAN address means no direct reachability."""
    import ipaddress
    try:
        ip = ipaddress.ip_address(external_ip or "")
    except ValueError:
        return False
    return ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")


def plan(*, listener_ready: bool, gateway_authenticated: bool, gateway_id: str,
         local_ip: str, existing: Mapping | None, journal: Journal | None,
         clock: Callable[[], float] = time.monotonic) -> Plan:
    """Decide the next action for TCP 6666. Pure; caller applies it via adapters."""
    now = clock()
    owned = (journal is not None and journal.gateway_id == gateway_id
             and journal.mapping.expires_at > now)
    if not listener_ready:
        if owned:
            return Plan(Action.RELEASE, "listener down; release owned mapping")
        return Plan(Action.NONE, "no local listener on 6666")
    if not gateway_authenticated:
        return Plan(Action.MANUAL, "gateway not authenticated; configure manually")
    if existing is not None and existing.external_port == PNODE_PORT:
        mine = (owned and existing.internal_ip == journal.mapping.internal_ip
                and existing.internal_port == journal.mapping.internal_port)
        if not mine:
            return Plan(Action.MANUAL, "foreign mapping on 6666; never overwritten")
        if existing.internal_ip != local_ip:
            return Plan(Action.REMAP, "local IP changed; reconcile owned mapping")
        ttl = existing.expires_at - now
        if ttl <= LEASE_SECONDS * RENEW_FRACTION:
            return Plan(Action.RENEW, "owned lease past renewal point")
        return Plan(Action.NONE, "owned lease healthy")
    if journal is not None and journal.gateway_id != gateway_id:
        return Plan(Action.CREATE, "router changed; journalled mapping is stale")
    return Plan(Action.CREATE, "no mapping on 6666")


def classify(*, external_ip: str | None, supported: bool, plan_action: Action,
             challenge_ok: bool | None, independent_observer: bool) -> Reach:
    """Honest reachability: open TCP alone never verifies; needs gateway-identity challenge."""
    if not supported:
        return Reach.UNSUPPORTED
    if is_cgnat(external_ip):
        return Reach.CGNAT
    if plan_action is Action.MANUAL:
        return Reach.CONFLICT
    if challenge_ok is True and independent_observer:
        return Reach.VERIFIED
    return Reach.UNVERIFIED
