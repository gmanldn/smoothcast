"""How a hosted room shows itself on the LAN (#3476, #2007). GTK-free.

One implementation for both hosts. ``advertise``/``unadvertise`` are the
room's zeroconf ``_http._tcp`` service that ``portal.Portal`` has always
published (its ``_advertise``/``_unadvertise`` delegate here), with the same
fields: the friendly name, the bound private address and port, ``path`` and
``name``. Nothing else is published.

``RoomPresence`` gives the daemon-hosted room what ``portal.Portal`` and
``cast_portal`` give the desktop room, in the same order: advertise, a
``peer_discovery.PeerDirectory`` sharing that zeroconf, then the house entry
name (``entry_name.EntryName``, claimed as primary) behind ``server.join_url``.
``close`` withdraws them in the desktop's order (entry name, peers, service);
the entry name's blocking close runs alongside the other two, so their goodbye
waits overlap inside the shutdown budget (#8843).

The desktop never hosts on loopback (``portal.Portal`` refuses it); the
daemon does when no LAN is available, and then nothing is advertised or
browsed: there is no LAN to tell. Every step is best effort and never raises.
"""
from __future__ import annotations

import ipaddress
import socket
import threading
import time
from typing import Any, Callable

import error_log
import mdns_names
import task_runtime

_LAN_NETS = (ipaddress.ip_network("10.0.0.0/8"),
             ipaddress.ip_network("172.16.0.0/12"),
             ipaddress.ip_network("192.168.0.0/16"))
# #9360: ride out the gap between two queue items instead of announcing "stopped".
PLAYING_HOLD_S = 5.0


def room_is_playing(state: Any) -> bool:
    """This room's own session only: another app on the TV (EXTERNAL) is not ours."""
    return (isinstance(state, dict) and state.get("active") is True
            and str(state.get("state", "")).upper() in {"PLAYING", "PAUSED", "BUFFERING"})


def is_lan_address(bind_ip: str) -> bool:
    """The private IPv4 ranges ``portal.Portal`` accepts for a LAN room."""
    try:
        address = ipaddress.IPv4Address(bind_ip)
    except ValueError:
        return False
    return any(address in network for network in _LAN_NETS)


def advertise(name: str, bind_ip: str, port: int) -> tuple[Any, Any]:
    """Best-effort mDNS advertisement so the friendly name resolves; ``(None, None)`` if not."""
    try:
        from zeroconf import ServiceInfo, Zeroconf
    except ImportError:
        return None, None
    zeroconf = None
    try:
        info = ServiceInfo(
            "_http._tcp.local.",
            f"SmoothCast on {name}._http._tcp.local.",
            addresses=[socket.inet_aton(bind_ip)],
            port=port,
            properties={"path": "/", "name": name},
            server=f"{name}.local.",
        )
        zeroconf = Zeroconf(interfaces=[bind_ip])
        zeroconf.register_service(info)
    except Exception:  # noqa: BLE001 - service registration is optional; close what opened
        if zeroconf is not None:
            try:
                zeroconf.close()
            except Exception:  # noqa: BLE001 - best-effort close
                error_log.log_throttled("room.advertise.close", "Room mDNS close failed",
                                        code="discovery.cleanup_failed")
        return None, None
    return zeroconf, info


def unadvertise(zeroconf: Any, info: Any) -> None:
    if zeroconf is None:
        return
    try:
        if info is not None:
            zeroconf.unregister_service(info)
    except Exception:  # noqa: BLE001 - best-effort unregister
        error_log.log_throttled("room.unadvertise", "Room mDNS goodbye failed",
                                code="discovery.cleanup_failed")
    try:
        zeroconf.close()
    except Exception:  # noqa: BLE001 - best-effort close
        error_log.log_throttled("room.unadvertise.close", "Room mDNS close failed",
                                code="discovery.cleanup_failed")


def _peer_directory(bind_ip: str, name: str, port: int, *, zeroconf: Any) -> Any:
    import peer_discovery
    return peer_discovery.PeerDirectory(bind_ip, name, port, zeroconf=zeroconf,
                                        instance_id=peer_discovery.stable_instance_id())


def _entry_name(bind_ip: str, port: int) -> Any:
    import entry_name
    return entry_name.EntryName(bind_ip, port)


class RoomPresence:
    """Advertise, browse peers and hold the entry name for one daemon-hosted room."""

    def __init__(self, server: Any, bind_ip: str, port: int, *, name: str | None = None,
                 advertise_fn: Callable[[str, str, int], tuple[Any, Any]] | None = None,
                 unadvertise_fn: Callable[[Any, Any], None] | None = None,
                 peers_factory: Callable[..., Any] | None = None,
                 entry_factory: Callable[[str, int], Any] | None = None) -> None:
        self.server = server
        self.bind_ip, self.port = bind_ip, int(port)
        self.url = f"http://{bind_ip}:{self.port}/"
        self._name = name
        self._advertise = advertise_fn or advertise
        self._unadvertise = unadvertise_fn or unadvertise
        self._peers_factory = peers_factory or _peer_directory
        self._entry_factory = entry_factory or _entry_name
        self._zeroconf: Any = None
        self._info: Any = None
        self.peers: Any = None
        self.entry: Any = None
        self._stop = threading.Event()

    def _announce_playing(self, peers: Any, peek: Callable[[], Any], wait: Callable[[int, float], int]) -> None:
        """Mirror the published room status into the peer advertisement, page open or not."""
        version, announced, last_playing = -1, False, 0.0
        while not self._stop.is_set():
            try:
                peeked = peek()
                if peeked is not None:
                    version = peeked[0]
                now = time.monotonic()
                if room_is_playing(peeked[1] if peeked is not None else None):
                    last_playing, announced = now, True
                elif announced and now - last_playing >= PLAYING_HOLD_S:
                    announced = False
                peers.set_playing(announced)
                wait(version, 1.0)
            except Exception:  # noqa: BLE001 - the flag is optional; the room runs without it
                error_log.log_throttled("room.playing", "Room playing flag unavailable",
                                        code="discovery.cleanup_failed")
                self._stop.wait(5.0)

    def start(self) -> None:
        # Screens and invites read the live join URL, as on the desktop.
        self.server.join_url = self.join_url
        self.server.peer_directory = None
        self.server.nodes_provider = None
        if not is_lan_address(self.bind_ip):
            return
        if self._name is None:
            self._name = mdns_names.friendly_name()
        name = self._name
        self._zeroconf, self._info = self._advertise(name, self.bind_ip, self.port)
        try:
            self.peers = self._peers_factory(self.bind_ip, name, self.port, zeroconf=self._zeroconf)
        except Exception:  # noqa: BLE001 - peer discovery is optional; run without it
            self.peers = None
            error_log.log("Room peer discovery unavailable", exc_info=True,
                          code="discovery.cleanup_failed")
        self.server.peer_directory = self.peers
        peek = getattr(self.server, "status_peek", None)
        wait = getattr(self.server, "status_wait", None)
        if getattr(self.peers, "set_playing", None) and peek is not None and wait is not None:
            peers, runtime = self.peers, task_runtime.shared()
            runtime.spawn_daemon("room-playing", runtime.scope(),
                                 lambda _scope: self._announce_playing(peers, peek, wait),
                                 thread_name="smoothcast-room-playing")
        # /nodes lists these, as the desktop's activity loop feeds it view.peers (#3537).
        self.server.nodes_provider = getattr(self.peers, "snapshot", None)
        try:
            entry = self._entry_factory(self.bind_ip, self.port)
            entry.apply(True)  # the daemon is the room's primary, as the window was at start
            self.entry = entry
        except Exception:  # noqa: BLE001 - the numeric URL keeps working
            self.entry = None
            error_log.log("House entry name unavailable", exc_info=True,
                          code="discovery.cleanup_failed")

    def join_url(self) -> str:
        """The stable entry name if claimed, else the numeric room URL (``Portal.join_url``)."""
        url = getattr(self.entry, "url", None) if self.entry is not None else None
        return url if isinstance(url, str) and url else self.url

    def close(self) -> None:
        self._stop.set()
        entry, self.entry = self.entry, None
        entry_closed = None
        if entry is not None:
            try:
                begin = getattr(entry, "begin_close", None)
                if begin is None:
                    entry.close()
                else:
                    entry_closed = task_runtime.alongside("entry-close", begin())
            except Exception:  # noqa: BLE001 - shutdown must finish
                error_log.log("House entry name did not close cleanly", exc_info=True,
                              code="discovery.cleanup_failed")
        peers, self.peers = self.peers, None
        self.server.peer_directory = self.server.nodes_provider = None
        if peers is not None:
            try:
                peers.close()
            except Exception:  # noqa: BLE001 - shutdown must finish
                error_log.log("Room peer discovery did not close cleanly", exc_info=True,
                              code="discovery.cleanup_failed")
        zeroconf, info, self._zeroconf, self._info = self._zeroconf, self._info, None, None
        self._unadvertise(zeroconf, info)
        if entry_closed is not None and not entry_closed():
            error_log.log("House entry name is still closing", code="discovery.cleanup_failed")
