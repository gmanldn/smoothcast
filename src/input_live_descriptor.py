"""Pure RTSP/RTP/UDP live-input descriptor (Refs #8199, parent #8178).

Parses a locator, validates it through ``input_url_policy`` and returns an
immutable descriptor. No DNS, sockets or network happen here; callers pass
already-resolved addresses.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from src.input_url_policy import check_input_url

LIVE_SCHEMES = frozenset({"rtsp", "rtp", "udp"})
_DEFAULT_PORTS = {"rtsp": 554}
_TRANSPORTS = ("tcp", "udp")


@dataclass(frozen=True)
class LiveInputDescriptor:
    scheme: str
    host: str
    port: int
    path: str
    transport: str  # "tcp" or "udp"
    multicast: bool
    low_latency: bool


@dataclass(frozen=True)
class LiveInputResult:
    descriptor: "LiveInputDescriptor | None"
    reason: str

    @property
    def ok(self) -> bool:
        return self.descriptor is not None


def _fail(reason: str) -> LiveInputResult:
    return LiveInputResult(None, reason)


def describe_live_input(locator: str, resolved_addrs=(), *, allow_private: bool = False,
                        prefer_tcp: bool = True) -> LiveInputResult:
    """Return a descriptor for an rtsp/rtp/udp locator, or a denial reason.

    ``?transport=tcp|udp`` on rtsp overrides *prefer_tcp*. rtp/udp are
    datagram-only; asking for tcp on them is rejected. Never raises.
    """
    text = (locator or "").strip()
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
    except ValueError:
        return _fail("malformed url")
    if scheme not in LIVE_SCHEMES:
        return _fail(f"scheme {scheme!r} is not a live input")
    decision = check_input_url(text, resolved_addrs, allow_private=allow_private)
    if not decision.allowed:
        return _fail(decision.reason)
    try:
        port = parts.port or _DEFAULT_PORTS.get(scheme)
        query = parse_qs(parts.query)
    except ValueError:
        return _fail("malformed url")
    if port is None or not (0 < port < 65536):
        return _fail("invalid port")
    requested = (query.get("transport") or [""])[-1].lower()
    if requested and requested not in _TRANSPORTS:
        return _fail("unknown transport")
    if scheme == "rtsp":
        transport = requested or ("tcp" if prefer_tcp else "udp")
    else:
        if requested == "tcp":
            return _fail("tcp transport unsupported for datagram input")
        transport = "udp"
    host = parts.hostname or ""
    try:
        import ipaddress
        multicast = ipaddress.ip_address(host.split("%", 1)[0]).is_multicast
    except ValueError:
        multicast = False
    return LiveInputResult(
        LiveInputDescriptor(scheme, host, port, parts.path, transport, multicast,
                            low_latency=scheme != "rtsp" or transport == "udp"),
        "ok",
    )
