"""Opt-in route/HLS diagnostics for a named private-LAN Chromecast target.

All active probes are only invoked by `smoothcast --network-check`. A local
socket route or loopback test cannot certify that another device reaches
the media port; print an exact second-host check instead. GTK-free.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import platform
import re
import socket
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import urlopen

import address_policy
import castctl
from server import HEALTH_BODY, HEALTH_PATH, PORT


CAST_PORT = 8009
_PRIVATE_LAN = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


def _lan_source(value: str) -> bool:
    """Require actual RFC1918 ranges, not Python's broader is_private."""
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return any(address in network for network in _PRIVATE_LAN)


_VPN_INTERFACE = re.compile(
    r"^(?:tun|tap|utun|wg|tailscale|ppp|zt|vpn|nordlynx)", re.I
)


_VIRTUAL_INTERFACE = re.compile(r"^(?:docker|br-|veth|virbr|vmnet|vboxnet|lo\b|vEthernet|cni|flannel|podman)", re.I)


_LOOPBACK_INTERFACE = re.compile(r"^(?:lo\d*|loopback\b.*)$", re.I)


def score_interfaces(names: list[str], route_iface: str | None = None) -> list[tuple[str, int]]:
    """Rank interface names best-first for LAN casting (#210). Pure.

    The interface the OS actually routes to the receiver wins; real NICs beat
    VPN/tunnel adapters, which beat virtual bridges and loopback. Ties keep input order.
    """
    def score(name: str) -> int:
        if route_iface and name == route_iface:
            return 100
        if _LOOPBACK_INTERFACE.match(name):
            return 0
        if _VIRTUAL_INTERFACE.match(name):
            return 5
        if _VPN_INTERFACE.match(name):
            return 10
        return 50
    return sorted(((n, score(n)) for n in names), key=lambda t: -t[1])


def classify_topology(*, source: str | None, receiver: str, tcp_ok: bool | None,
                      discovered: bool | None, route_iface: str | None = None,
                      netmask_bits: int | None = None) -> tuple[str, str]:
    """Name the likely network problem as (code, plain advice). Pure (#210).

    ``tcp_ok``/``discovered`` are None when untested. Codes: ok, no_route, vpn_route,
    other_subnet, client_isolation, mdns_blocked, unreachable.
    """
    if source is None:
        return "no_route", "No network route to the TV. Check Wi-Fi/Ethernet is connected."
    if route_iface and _VPN_INTERFACE.match(route_iface):
        return "vpn_route", "Traffic to the TV goes through a VPN. Enable local network access or split tunnel."
    try:
        source_ip = ipaddress.ip_address(source)
        receiver_ip = ipaddress.ip_address(receiver)
        prefix = netmask_bits if netmask_bits is not None else (
            24 if source_ip.version == 4 else 64
        )
        max_prefix = source_ip.max_prefixlen
        if not 0 <= prefix <= max_prefix:
            raise ValueError("invalid prefix length")
        same = (
            source_ip.version == receiver_ip.version
            and receiver_ip in ipaddress.ip_network(f"{source_ip}/{prefix}", strict=False)
        )
    except ValueError:
        same = False
    if not same and tcp_ok is not True:
        return "other_subnet", "The TV is on a different network or VLAN; put both on one network or enter its address manually."
    if tcp_ok is False:
        return "client_isolation", "The TV does not answer. Guest Wi-Fi or client isolation may block devices from each other."
    if tcp_ok and discovered is False:
        return "mdns_blocked", "The TV is reachable but not discovered. Multicast looks blocked; add it by address."
    return "ok", ""


def _valid_source(value: str) -> str | None:
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return None
    if (address.is_unspecified or address.is_loopback
            or address.is_link_local or address.is_multicast):
        return None
    return str(address)


def receiver_url_host(value: str) -> str | None:
    """Host part of a URL a receiver must fetch, or None if unsafe to publish.

    IPv4 stays bare and IPv6 is bracketed. Link-local, zone-scoped (``%eth0``),
    loopback, multicast and unspecified addresses only mean something on this
    host, so they are never handed to a TV; prefer global/ULA IPv6 or IPv4.
    """
    text = str(value or "").strip().strip("[]")
    if not text or "%" in text:
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if (address.is_unspecified or address.is_loopback
            or address.is_link_local or address.is_multicast):
        return None
    return f"[{address.compressed}]" if address.version == 6 else str(address)


def choose_advertised_host(addresses: list[str], prefer_ipv6: bool = False) -> str | None:
    """Pick one publishable host from a dual-stack address list (#210). Pure.

    Unsafe entries (link-local, zone ids, loopback...) are skipped. IPv4 is
    preferred unless ``prefer_ipv6``; an IPv6-only receiver still gets IPv6.
    """
    hosts = [h for h in (receiver_url_host(a) for a in addresses) if h]
    v6 = [h for h in hosts if h.startswith("[")]
    v4 = [h for h in hosts if not h.startswith("[")]
    ordered = v6 + v4 if prefer_ipv6 else v4 + v6
    return ordered[0] if ordered else None


def receiver_url(host: str, port: int, path: str = "") -> str | None:
    """``http://host:port/path`` for a receiver, IPv6-safe; None if unpublishable."""
    url_host = receiver_url_host(host)
    try:
        port_number = int(port)
    except (TypeError, ValueError, OverflowError):
        return None
    if url_host is None or isinstance(port, bool) or not 0 < port_number < 65536:
        return None
    return f"http://{url_host}:{port_number}/{path.lstrip('/')}"


def route_source(
    receiver: str, *, socket_factory=socket.socket,
) -> tuple[str | None, str | None]:
    """Determine local source IPv4 without sending any UDP packets."""
    try:
        with socket_factory(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((receiver, CAST_PORT))
            address = probe.getsockname()[0]
        source = _valid_source(str(address))
        return source, None if source else "No usable local IPv4 for the receiver route"
    except (OSError, ValueError, TypeError) as exc:
        return None, f"Receiver route lookup failed: {type(exc).__name__}"


def route_source6(
    receiver: str, *, socket_factory=socket.socket,
) -> tuple[str | None, str | None]:
    """Local global/ULA IPv6 the OS routes to *receiver* (no packets sent), else (None, reason).

    Link-local and zone-scoped sources are rejected: they mean nothing to a TV (#210).
    """
    try:
        with socket_factory(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            probe.connect((receiver, CAST_PORT))
            address = str(probe.getsockname()[0])
    except (OSError, ValueError, TypeError) as exc:
        return None, f"Receiver IPv6 route lookup failed: {type(exc).__name__}"
    host = receiver_url_host(address)
    if host is None:
        return None, "No global or ULA IPv6 address routes to the receiver"
    return host.strip("[]"), None


def route_source_for(
    receiver: str, *, socket_factory=socket.socket,
) -> tuple[str | None, str | None]:
    """Source address from the real route, picking the family of *receiver* (#210).

    IPv6 literals use the IPv6 route (global/ULA only); anything else uses IPv4.
    """
    text = str(receiver or "").strip().strip("[]")
    try:
        is_v6 = ipaddress.ip_address(text.split("%", 1)[0]).version == 6
    except ValueError:
        is_v6 = False
    if is_v6:
        return route_source6(text, socket_factory=socket_factory)
    return route_source(receiver, socket_factory=socket_factory)


def interface_name(
    receiver: str, source: str | None, *,
    os_name: str, run=subprocess.run,
) -> str | None:
    """Best-effort OS route metadata, never a proof of receiver reachability."""
    if source is None:
        return None
    if os_name == "Linux":
        command = ["ip", "-j", "route", "get", receiver]
    elif os_name == "Darwin":
        command = ["route", "-n", "get", receiver]
    elif os_name == "Windows":
        family = "IPv4"
        literal = _valid_source(source)
        if literal is None:
            host = receiver_url_host(source)  # global/ULA IPv6 only (#210)
            literal = host.strip("[]") if host and host.startswith("[") else None
            family = "IPv6"
        if literal != source:
            return None  # never embed anything but a validated IP literal
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                   f"(Get-NetIPAddress -AddressFamily {family} -IPAddress '{source}').InterfaceAlias"]
    else:
        return None
    try:
        result = run(
            command, capture_output=True, text=True, timeout=2, check=False,
        )
        if result.returncode != 0:
            return None
        if os_name == "Linux":
            routes = json.loads(result.stdout)
            if not isinstance(routes, list) or not routes:
                return None
            route = routes[0]
            if not isinstance(route, dict) or route.get("prefsrc", route.get("src")) != source:
                return None
            name = str(route.get("dev") or "")
        elif os_name == "Windows":
            name = result.stdout.strip()
            return name if re.fullmatch(r"[\w .()-]{1,64}", name) else None
        else:
            match = re.search(r"^\s*interface:\s*([\w.-]+)\s*$", result.stdout, re.M)
            name = match.group(1) if match else ""
        return name if re.fullmatch(r"[\w.-]{1,64}", name) else None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
        return None


def check_receiver_port(
    receiver: str, *, connect=socket.create_connection,
) -> str:
    """Probe the Cast control port without sending an application command."""
    try:
        with connect((receiver, CAST_PORT), timeout=2):
            return "reachable"
    except (OSError, TimeoutError):
        return "unreachable_or_filtered"


def active_port() -> int:
    """Port of the running HLS stream (it may be a fallback), else the default."""
    try:
        import streamer
        state = streamer.load_session()
        port = urlsplit(state.stream_url).port if state and state.stream_url else None
    except Exception:  # noqa: BLE001 - unreadable session falls back to the default port
        return PORT
    return port if port and 1024 <= port <= 65535 else PORT


def check_local_hls(*, open_url=urlopen, port: int | None = None) -> str:
    """Verify the local HLS HTTP server's exact health response, not LAN reach."""
    port = PORT if port is None else port
    try:
        with open_url(f"http://127.0.0.1:{port}{HEALTH_PATH}", timeout=2) as response:
            body = response.read(len(HEALTH_BODY) + 1)
            return "healthy" if body == HEALTH_BODY else "unexpected_response"
    except (OSError, ValueError, TimeoutError):
        return "not_responding"


def report(
    receiver: str, *, socket_factory=socket.socket,
    connect=socket.create_connection, open_url=urlopen,
    run=subprocess.run, os_name: str | None = None,
) -> dict:
    """Produce a local-only diagnostic, with honest remote-check uncertainty."""
    target = castctl.validate_manual_target(receiver)
    if not _lan_source(target):
        raise ValueError("Network check requires a private RFC1918 Cast IPv4 address")
    source, route_error = route_source(target, socket_factory=socket_factory)
    name = interface_name(
        target, source, os_name=os_name or platform.system(), run=run,
    )
    port_state = check_receiver_port(target, connect=connect) if source else "not_checked"
    port = active_port()
    local_health = check_local_hls(open_url=open_url, port=port)
    # Only private interface addresses should be recommended for access from
    # another LAN machine. A public/loopback result must not yield a link.
    private = bool(source and _lan_source(source))
    second_host_url = (
        f"http://{source}:{port}{HEALTH_PATH}" if source and private else None
    )
    tcp = None if port_state == "not_checked" else port_state == "reachable"
    topo_code, topo_advice = classify_topology(
        source=source, receiver=target, tcp_ok=tcp, discovered=None, route_iface=name)
    return {
        "topology": topo_code,
        "topology_advice": topo_advice,
        "receiver_ip": target,
        "receiver_cast_tcp_port": CAST_PORT,
        "receiver_cast_port": port_state,
        "selected_source_ipv4": source,
        "selected_interface": name,
        "route_error": route_error,
        "vpn_interface_suspected": bool(_VPN_INTERFACE.match(name)) if name else None,
        "route_warning": address_policy.route_warning(name) if name else None,
        "local_hls_health": local_health,
        "second_host_health_url": second_host_url,
        "inbound_hls_reachability": "not_verified_from_second_host",
        "firewall_diagnosis": "unknown_without_second_host_test",
        "interpretation": [
            "A selected source address means the OS has a route, not that the receiver is reachable.",
            "Cast TCP port failures may mean receiver offline, VPN isolation, or firewall; not proof of one cause.",
            "A healthy loopback HLS response does NOT prove the television can connect to this computer.",
            "Open second_host_health_url from another LAN device to test actual inbound media-port reachability.",
            "A VPN-like interface name is a diagnostic clue, not a confirmed VPN or firewall fault.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="smoothcast --network-check",
        description="Check local Cast route, port and HLS health without opening GTK",
    )
    parser.add_argument("receiver", help="Private IPv4 address of your Chromecast")
    args = parser.parse_args(argv)
    try:
        result = report(args.receiver)
    except ValueError as exc:
        print(f"SmoothCast network check: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
