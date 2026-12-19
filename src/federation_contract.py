"""Federated-room contract (#8443): the pure, inert definition of what WAN access may ever be.

Nothing here opens a socket, maps a port, touches a firewall or reads the network. It pins the
protocol version, identities, the role/capability table, the invite format, the PIN and its
throttle, and the default-off switch, so the later tickets (#8444-#8448) build on one reviewed
contract. The design and threat model live in docs/FEDERATION.md.
"""
from __future__ import annotations

import hmac
import ipaddress
import re
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote, urlsplit

PROTOCOL = "smoothcast-federation"
VERSION = 1
PORT = 6666
SSH_SUBSYSTEM = "smoothcast-federation-v1"
SCHEME = "smoothcast-federation"
PIN_DIGITS = 8
PIN_TTL_S = 900
SOURCE_FAILS, ROOM_FAILS, FAIL_WINDOW_S = 5, 20, 600
MAX_ROOM_NAME = 64
MAX_SITES, MAX_GUEST_DEVICES, MAX_SESSIONS = 8, 64, 128

ROLE_SITE, ROLE_GUEST = "site_gateway", "guest"
# Role -> the only operations a WAN peer of that role may ask for. Owner actions never cross the WAN.
CAPABILITIES: dict[str, frozenset[str]] = {
    ROLE_SITE: frozenset({"room.sync", "queue.read", "queue.propose", "cast.request", "media.range", "presence"}),
    ROLE_GUEST: frozenset({"queue.read", "queue.propose", "cast.request", "media.range", "presence"}),
}
# Capabilities the federation gateway must never grant, whatever the role or the invite.
FORBIDDEN = frozenset({
    "shell", "pty", "exec", "port_forward", "agent_forward", "sftp", "subnet_bridge", "private_proxy",
    "admin", "settings.write", "update.apply", "library.browse", "fs.read", "device.control_raw",
})
# Local services that stay private to the LAN and are never reachable through the gateway.
LAN_ONLY_SERVICES = frozenset({"portal", "media_listener", "mdns", "ssdp", "admin", "updater", "os_ssh"})
ROLE_FOR_PEER = {"native_site": ROLE_SITE, "native_guest": ROLE_GUEST, "browser_guest": ROLE_GUEST}


@dataclass(frozen=True)
class FederationConfig:
    """Owner opt-in. Default is off: no listener, no mapping, no firewall rule, LAN-only."""

    enabled: bool = False
    room_name: str = ""
    port: int = PORT

    def __post_init__(self):
        if self.port != PORT:
            raise ValueError("federation uses exactly TCP 6666")

    @property
    def listener_allowed(self) -> bool:
        return self.enabled and valid_room_name(self.room_name)


def valid_room_name(name: object) -> bool:
    return (isinstance(name, str) and 1 <= len(name) <= MAX_ROOM_NAME and name == name.strip()
            and all(c.isprintable() and c not in "<>\"'`\\/" for c in name))


def allowed(role: str, capability: str) -> bool:
    """Default deny: unknown role or capability, and every FORBIDDEN one, is refused."""
    return capability not in FORBIDDEN and capability in CAPABILITIES.get(role, frozenset())


def new_pin(rng=secrets.randbelow) -> str:
    """Exactly eight decimal digits from a CSPRNG, zero padded (about 26.6 bits: enrolment only)."""
    return f"{rng(10 ** PIN_DIGITS):0{PIN_DIGITS}d}"


def new_room_id() -> str:
    """Stable opaque room identity; the display name is not globally unique."""
    return "r_" + secrets.token_hex(16)


@dataclass
class PinGate:
    """One room's PIN: expiry, rotation and throttling by source and room. Pure; the clock is injected."""

    clock: object = time.monotonic
    pin: str = ""
    issued: float = 0.0
    fails: dict = field(default_factory=dict)  # source -> [monotonic failure times]
    room_fails: list = field(default_factory=list)
    revoked: bool = True

    def rotate(self) -> str:
        self.pin, self.issued, self.revoked = new_pin(), self.clock(), False
        self.fails, self.room_fails = {}, []
        return self.pin

    def close(self) -> None:
        self.pin, self.revoked = "", True

    def _recent(self, times: list, now: float) -> list:
        times[:] = [t for t in times if now - t < FAIL_WINDOW_S]
        return times

    def check(self, source: str, attempt: str) -> str:
        """Return ok | closed | expired | throttled | wrong. A throttled source never learns if it was right."""
        now = self.clock()
        if self.revoked or not self.pin:
            return "closed"
        if now - self.issued > PIN_TTL_S:
            self.close()
            return "expired"
        mine = self._recent(self.fails.setdefault(source, []), now)
        room = self._recent(self.room_fails, now)
        if len(room) >= ROOM_FAILS:
            self.close()  # guessing across many sources: burn the PIN, the owner must regenerate
            return "closed"
        if len(mine) >= SOURCE_FAILS:
            return "throttled"
        if hmac.compare_digest(attempt.encode(), self.pin.encode()) and re.fullmatch(r"\d{8}", attempt):
            self.fails.pop(source, None)
            self.close()  # single use: the enrolled device now holds its own revocable key
            return "ok"
        mine.append(now)
        room.append(now)
        return "wrong"


@dataclass(frozen=True)
class Invite:
    host: str
    port: int
    room_name: str
    host_key_sha256: str
    pin: str | None = None  # only ever in the fragment, with a secret warning, and stripped on use


def _public_endpoint(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return bool(re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", host)) and "." in host
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)


def format_invite(inv: Invite) -> str:
    if not (valid_room_name(inv.room_name) and _public_endpoint(inv.host) and inv.port == PORT
            and re.fullmatch(r"[A-Za-z0-9_-]{43}", inv.host_key_sha256)):
        raise ValueError("invalid invite")
    host = f"[{inv.host}]" if ":" in inv.host else inv.host
    url = f"{SCHEME}://{host}:{inv.port}/v{VERSION}?room={quote(inv.room_name, safe='')}&fp={inv.host_key_sha256}"
    return url + (f"#pin={inv.pin}" if inv.pin else "")


def parse_invite(link: str) -> Invite:
    """Strict parse. Name alone never resolves a room: the endpoint and pinned host key come with the link."""
    u = urlsplit(link)
    q = {k: v for k, v in parse_qs(u.query, strict_parsing=True).items()}
    try:
        if u.scheme != SCHEME or u.path != f"/v{VERSION}" or u.username or u.password or set(q) != {"room", "fp"} \
                or any(len(v) != 1 for v in q.values()) or u.port != PORT or not u.hostname:
            raise ValueError
        pin = None
        if u.fragment:
            m = re.fullmatch(r"pin=(\d{8})", u.fragment)
            if not m:
                raise ValueError
            pin = m.group(1)
        inv = Invite(u.hostname, u.port, q["room"][0], q["fp"][0], pin)
        format_invite(Invite(inv.host, inv.port, inv.room_name, inv.host_key_sha256))
    except ValueError:
        raise ValueError("invalid invite") from None
    return inv


def without_secret(inv: Invite) -> Invite:
    """What is kept after use: the PIN is stripped."""
    return Invite(inv.host, inv.port, inv.room_name, inv.host_key_sha256, None)


def redact(text: str) -> str:
    """Diagnostics never carry a PIN or an invite secret."""
    return re.sub(r"(pin=)\d{8}|\b\d{8}\b", lambda m: (m.group(1) or "") + "********", text)
