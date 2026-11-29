"""Pure interface scoring for choosing the LAN adapter to advertise (#210).

No sockets or OS calls: callers pass what they enumerated. Virtual, VPN and
loopback adapters (Docker, Hyper-V ``vEthernet``, VMware, VirtualBox, WSL,
Tailscale, WireGuard, TAP/TUN, Npcap) are only chosen when they are the real
route to the receiver, never by default.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

_VIRTUAL = re.compile(
    r"^(lo\b|docker|br-|veth|virbr|vboxnet|vmnet|vmware|virtualbox|vethernet|hyper-v|wsl|"
    r"loopback|npcap|isatap|teredo|6to4|bluetooth)", re.I)
_TUNNEL = re.compile(r"^(tun|tap|wg|utun|ppp|tailscale|zt|zerotier|openvpn|wireguard|nordlynx|proton)", re.I)


@dataclass(frozen=True)
class Candidate:
    name: str
    address: str
    up: bool = True


def kind(name: str) -> str:
    """``virtual``, ``tunnel`` or ``physical`` from the adapter name alone."""
    if _VIRTUAL.search(name.strip()):
        return "virtual"
    if _TUNNEL.search(name.strip()):
        return "tunnel"
    return "physical"


def score(c: Candidate, *, route_name: str | None = None, preferred: str | None = None) -> int:
    """Higher is better; negative means never advertise this address."""
    if not c.up:
        return -1
    try:
        ip = ipaddress.ip_address(c.address.split("%", 1)[0])
    except ValueError:
        return -1
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return -1
    if ip.version == 6 and ip.is_link_local:
        return -1  # a zone id is meaningless to a receiver
    if route_name is not None and c.name == route_name:
        value = 1000
    elif preferred and c.name == preferred:
        value = 900
    else:
        value = {"physical": 100, "tunnel": 10, "virtual": 5}[kind(c.name)]
    if ip.is_private:
        value += 20
    if ip.version == 4:
        value += 5  # IPv4 first for receivers that cannot take IPv6
    return value


def best(candidates: list[Candidate], *, route_name: str | None = None,
         preferred: str | None = None) -> Candidate | None:
    ranked = sorted(((score(c, route_name=route_name, preferred=preferred), c) for c in candidates),
                    key=lambda t: (-t[0], t[1].name, t[1].address))
    return ranked[0][1] if ranked and ranked[0][0] >= 0 else None


def tunnel_warning(chosen: Candidate | None) -> str | None:
    """Guidance when the route to the receiver goes through a tunnel adapter."""
    if chosen is not None and kind(chosen.name) == "tunnel":
        return ("The route to your TV goes through a VPN adapter. Enable split tunnelling "
                "or local network access in your VPN, then try again.")
    return None
