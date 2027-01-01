"""Bounded, local-only discovery of other SmoothCast room hosts."""
from __future__ import annotations

from dataclasses import dataclass
import error_log
import hashlib
import ipaddress
from pathlib import Path
import re
import secrets
import socket
import threading
import time
from typing import Any, cast
import uuid

import paths

# zeroconf costs ~60 ms to import, so it is resolved on first use, not at startup
# (#463). Module-level names stay patchable for tests.
Zeroconf: Any = None
ServiceInfo: Any = None
ServiceBrowser: Any = None


def _ensure_zeroconf() -> None:
    global Zeroconf, ServiceInfo, ServiceBrowser
    if Zeroconf is None or ServiceInfo is None or ServiceBrowser is None:
        import zeroconf
        Zeroconf = Zeroconf or zeroconf.Zeroconf
        ServiceInfo = ServiceInfo or zeroconf.ServiceInfo
        ServiceBrowser = ServiceBrowser or zeroconf.ServiceBrowser

SERVICE_TYPE = "_smoothcast._tcp.local."
PROTOCOL_VERSION = 1
PEER_TTL_SECONDS = 45
_NETWORK_CARDS = Path("/sys/class/net")  # Linux only; absent elsewhere
MAX_PEERS = 64
_PRIVATE_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_INSTANCE_ID = re.compile(r"^[a-f0-9]{32}$")
_PLAYING = re.compile(r"^1(?:\.[0-9a-f]{8})?\Z")
_DNS_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
LOCAL_CAPABILITIES = ("room", "video-upload", "remote-cast", "screens")


@dataclass(frozen=True)
class Peer:
    instance_id: str
    name: str
    address: str
    port: int
    version: int
    capabilities: tuple[str, ...]
    last_seen: float
    playing: bool = False  # #9360: the one bit a room says about its session

    @property
    def compatible(self) -> bool:
        return self.version == PROTOCOL_VERSION

    def public(self) -> dict[str, Any]:
        return {
            "id": self.instance_id,
            "name": self.name,
            "version": self.version,
            "compatible": self.compatible,
            "capabilities": list(self.capabilities),
            "url": f"http://{self.address}:{self.port}/",
            "playing": self.playing,
        }


def _hardware_address() -> int:
    """This computer's network address as a number, the same in every process.

    Newer Python on Linux asks only tools such as ``ip`` and ``ifconfig``; without one it
    makes a number up per process, marked by the multicast bit. Then ask the kernel.
    """
    node = uuid.getnode()
    if not node >> 40 & 1:
        return node
    found = []
    for nic in _NETWORK_CARDS.glob("*"):
        try:
            kind, index, address = (
                int((nic / name).read_text("ascii").strip().replace(":", ""), base)
                for name, base in (("addr_assign_type", 10), ("ifindex", 10), ("address", 16)))
        except (OSError, ValueError):  # gone again, or not a card with an address
            continue
        if 0 < address < 1 << 48:
            found.append((kind, index, address))
    return min(found)[2] if found else node  # kind 0, burnt in, before one set by software


def stable_instance_id() -> str:
    """The same id after every restart, so peers see one computer and not a second (#9317).

    Derived rather than stored: a copied configuration on another computer (or
    another user's profile) still announces its own id.
    """
    seed = f"{_hardware_address()}|{socket.gethostname()}|{paths.config_dir()}"
    return hashlib.sha256(seed.encode("utf-8", "surrogateescape")).hexdigest()[:32]


def parse_peer(instance_id: object, name: object, version: object,
               capabilities: object, addresses: object, port: object,
               *, now: float, own_id: str = "", playing: object = "") -> Peer | None:
    """Validate untrusted service data and choose one private IPv4 endpoint."""
    if not isinstance(instance_id, str) or not _INSTANCE_ID.fullmatch(instance_id):
        return None
    if instance_id == own_id:
        return None
    if not isinstance(name, str) or not _DNS_NAME.fullmatch(name):
        return None
    if (not isinstance(version, str) or not 1 <= len(version) <= 5
            or not version.isascii() or not version.isdecimal()):
        return None
    parsed_version = int(version)
    if parsed_version < 1 or parsed_version > 65535:
        return None
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return None
    if isinstance(capabilities, str):
        caps = tuple(sorted({part for part in capabilities.split(",")
                             if part in LOCAL_CAPABILITIES}))
    else:
        caps = ()
    if not isinstance(addresses, (list, tuple)):
        return None
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(address, ipaddress.IPv4Address) and any(
                address in network for network in _PRIVATE_NETWORKS):
            return Peer(instance_id, name, str(address), port,
                        parsed_version, caps, now,
                        isinstance(playing, str) and _PLAYING.match(playing) is not None)
    return None


class PeerDirectory:  # a duck-typed zeroconf ServiceListener
    """Advertise this room and keep a bounded, expiring list of LAN peers."""

    def __init__(self, bind_ip: str, name: str, port: int, *, instance_id: str | None = None,
                 clock=time.monotonic, zeroconf: Any = None) -> None:
        try:
            address = ipaddress.IPv4Address(bind_ip)
        except ipaddress.AddressValueError as exc:
            raise ValueError("bind_ip must be a private IPv4 address") from exc
        if not any(address in network for network in _PRIVATE_NETWORKS):
            raise ValueError("bind_ip must be a private IPv4 address")
        if not isinstance(name, str) or not _DNS_NAME.fullmatch(name):
            raise ValueError("name must be a lowercase DNS label")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("port must be in the valid TCP port range")
        self.instance_id = instance_id or secrets.token_hex(16)
        if not _INSTANCE_ID.fullmatch(self.instance_id):
            raise ValueError("instance_id must be 128-bit lowercase hex")
        self.name = name
        # Per start, not the instance id: a crashed room's record may still be cached.
        self._service_name = f"{name}-{secrets.token_hex(4)}.{SERVICE_TYPE}"
        self._clock = clock
        self._lock = threading.RLock()
        self._peers: dict[str, Peer] = {}
        self._closed = False
        self._announce = threading.Lock()  # orders re-announcements before the goodbye
        self._playing = False
        self._bind_ip, self._port = bind_ip, port
        self._owns_zeroconf = zeroconf is None
        self._zc: Any = zeroconf
        self._browser: Any = None
        self._service: Any = None
        _ensure_zeroconf()
        try:
            if self._zc is None:
                self._zc = Zeroconf(interfaces=[bind_ip])
            self._service = self._service_info()
            self._zc.register_service(self._service)
            self._browser = ServiceBrowser(self._zc, SERVICE_TYPE, listener=cast(Any, self))
        except Exception:  # noqa: BLE001 - cleanup then re-raise
            self.close()
            raise

    def _service_info(self, *, changed: bool = False) -> Any:
        # A re-announcement never repeats an earlier value: peers cache TXT records,
        # and one that returns to a cached value is read as the one it replaced.
        flag = "1" if self._playing else "0"
        if changed:
            flag = f"{flag}.{secrets.token_hex(4)}"
        return ServiceInfo(
            SERVICE_TYPE,
            self._service_name,
            addresses=[socket.inet_aton(self._bind_ip)],
            port=self._port,
            host_ttl=PEER_TTL_SECONDS,
            other_ttl=PEER_TTL_SECONDS,
            properties={
                "id": self.instance_id,
                "name": self.name,
                "version": str(PROTOCOL_VERSION),
                "capabilities": ",".join(LOCAL_CAPABILITIES),
                "playing": flag,
            },
            server=f"{self.name}.local.",
        )

    def set_playing(self, playing: bool) -> None:
        """Re-announce only when the flag changes. Blocks on the network: never call from a UI or HTTP thread."""
        with self._announce:
            if self._closed or bool(playing) == self._playing:
                return
            self._playing = bool(playing)
            try:
                service = self._service_info(changed=True)
                self._zc.update_service(service)
                self._service = service
            except Exception:  # noqa: BLE001 - discovery is optional; the next change retries
                self._playing = not self._playing
                error_log.log_throttled("peer.announce", "Peer playing flag not announced",
                                        code="discovery.cleanup_failed")

    @staticmethod
    def _text(properties: dict, key: str) -> str:
        value = properties.get(key.encode("ascii"), properties.get(key, ""))
        if isinstance(value, bytes):
            return value.decode("utf-8", "strict")
        return value if isinstance(value, str) else ""

    def add_service(self, zeroconf: Any, service_type: str, name: str) -> None:
        self._load_service(zeroconf, service_type, name)

    def update_service(self, zeroconf: Any, service_type: str, name: str) -> None:
        self._load_service(zeroconf, service_type, name)

    def remove_service(self, _zeroconf: Any, _service_type: str, name: str) -> None:
        with self._lock:
            self._peers.pop(name, None)

    def _load_service(self, zeroconf: Any, service_type: str, name: str) -> None:
        try:
            info = zeroconf.get_service_info(service_type, name, timeout=1000)
            if info is None:
                return
            properties = info.properties or {}
            peer = parse_peer(
                self._text(properties, "id"), self._text(properties, "name"),
                self._text(properties, "version"),
                self._text(properties, "capabilities"), info.parsed_addresses(),
                info.port, now=self._clock(), own_id=self.instance_id,
                playing=self._text(properties, "playing"),
            )
        except Exception:  # noqa: BLE001 - a malformed advertisement is ignored
            return
        if peer is None:
            return
        with self._lock:
            if self._closed:
                return
            self._peers[name] = peer
            if len(self._peers) > MAX_PEERS:
                oldest = min(self._peers, key=lambda service: self._peers[service].last_seen)
                del self._peers[oldest]

    def snapshot(self) -> list[dict[str, Any]]:
        # Zeroconf refreshes cached records and emits removals on goodbye or
        # DNS expiry. An unchanged live record need not emit update callbacks.
        with self._lock:
            unique: dict[str, Peer] = {}
            for peer in self._peers.values():
                current = unique.get(peer.instance_id)
                if current is None or peer.last_seen >= current.last_seen:
                    unique[peer.instance_id] = peer
            peers = sorted(unique.values(), key=lambda item: (item.name.casefold(), item.instance_id))
            return [peer.public() for peer in peers]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._peers.clear()
        browser, self._browser = self._browser, None
        if browser is not None:
            try:
                browser.cancel()
            except Exception:  # noqa: BLE001 - best-effort browser cancel on close
                error_log.log("Peer browser cancel failed", exc_info=True, code="discovery.cleanup_failed")
        with self._announce:  # an in-flight announcement must not follow the goodbye
            pass
        zeroconf = self._zc
        if zeroconf is not None:
            try:
                if self._service is not None:
                    zeroconf.unregister_service(self._service)
            except Exception:  # noqa: BLE001 - best-effort unregister on close
                error_log.log("Peer service unregister failed", exc_info=True, code="discovery.cleanup_failed")
            self._zc = None
            if self._owns_zeroconf:
                try:
                    zeroconf.close()
                except Exception:  # noqa: BLE001 - best-effort close
                    error_log.log("Peer zeroconf close failed", exc_info=True, code="discovery.cleanup_failed")
