"""The house mesh for the daemon-hosted web room (#3477, #2007). GTK-free.

The desktop starts ``cast_mesh`` when its portal starts, pushes the room's people
and screens to it from a 1 s timer, and stops it with the portal. ``DaemonMesh``
does the same for ``HostedPortal`` through the same ``cast_mesh`` functions, so
the consent and privacy rules are the desktop's, unchanged:

- on by default on a private LAN; ``mesh_enabled: false`` in config.json turns it
  off and then nothing opens a socket or starts a thread;
- remote link acquisition follows ``mesh_remote_acquisition`` /
  ``mesh_accept_acquisition``, read live from config.json by ``cast_mesh``;
- the house name (``smoothcast.local``) is reused when the host already owns an
  ``_entry_name`` (e.g. an mDNS hook), otherwise ``cast_mesh`` owns one.

The mesh only runs on a private, non-loopback address: a loopback-only room has
no house to join, and ``/api/mesh`` keeps saying the mesh is not running.
"""
from __future__ import annotations

import ipaddress
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import task_runtime

PUSH_SECONDS = 1.0     # the desktop's portal activity timer
STABLE_SECONDS = 10.0  # a new LAN address must hold this long before the mesh follows it
RESTART_GAP = 60.0     # at most one (re)start per minute: no restart storms

Discovered = Callable[[], tuple]  # () -> (cast_devices, dlna_renderers)


def mesh_address(bind_ip: str) -> str | None:
    """The address the mesh may use: a private, non-loopback IPv4, else None."""
    try:
        address = ipaddress.IPv4Address(bind_ip)
    except ValueError:
        return None
    return str(address) if address.is_private and not address.is_loopback else None


class DaemonMesh:
    """Run ``cast_mesh`` beside a bound room server; ``close`` stops it.

    *host* is the ``HeadlessPortalHost`` and plays the desktop window's part for
    ``cast_mesh`` (``_portal``, ``cfg``, ``_entry_name``, ``_closing``, ``_mesh``).
    ``ensure`` is the daemon ``ScCore``'s per-tick hook (its own thread): it recovers an
    unhealthy mesh and follows a LAN address change once it is stable. *discovered*
    returns the daemon's current Cast/DLNA scan lists for the mesh (none until the
    daemon has a receiver directory). *presence* is the room's ``RoomPresence``: its mDNS
    peer snapshot is what the house library (``host._mesh_library``) observes, as on the desktop.
    """

    def __init__(self, host, server, *, name: str, port: int, bind_ip: str,
                 interval: float = PUSH_SECONDS, discovered: Discovered | None = None,
                 presence=None, clock: Callable[[], float] = time.monotonic) -> None:
        self.host = host
        self.server = server
        self.bind_ip = bind_ip
        self.address = mesh_address(bind_ip)
        self.restarts = 0
        self._room_port = port
        self._interval = interval
        self._discovered = discovered
        self._presence = presence
        self._observing = None                    # the in-flight library peer observation
        self._clock = clock
        self._lock = threading.Lock()
        self._closed = False
        self._asked = False                       # cast_mesh.start was called at least once
        self._last_start = float("-inf")
        self._candidate: tuple[str, float] | None = None
        self._scope: task_runtime.Scope | None = None
        # The desktop Portal fields cast_mesh reads; the room server is the shared one.
        host._portal = SimpleNamespace(server=server, name=name, port=port,
                                       uploads=server.uploads, room=server.room)

    @property
    def service(self):
        return getattr(self.host, "_mesh", None)

    def start(self) -> bool:
        """Start the mesh when the address allows it; returns whether a start was asked."""
        with self._lock:
            if self._closed or self.address is None:
                return False
            self._start_locked(self.address)
            return True

    def _start_locked(self, address: str) -> None:
        import cast_mesh
        # Peers learn the room port only where the room really listens (the bind is fixed).
        self.host._portal.port = self._room_port if address == self.bind_ip else None
        self.address = address
        self._asked = True
        self._last_start = self._clock()
        cast_mesh.start(self.host, address)
        if self._scope is None:
            runtime = task_runtime.shared()
            scope = self._scope = runtime.scope()
            if runtime.spawn_daemon("mesh-clients", scope, self._push_loop,
                                    thread_name="sc-core-mesh-clients") is None:
                scope.cancel()

    def ensure(self, address: str | None) -> None:
        """Keep the mesh alive on the current LAN address; called from every core tick."""
        lan = mesh_address(address) if isinstance(address, str) else None
        with self._lock:
            if self._closed or lan is None:
                self._candidate = None
                return
            now = self._clock()
            if lan != self.address:
                if self._candidate is None or self._candidate[0] != lan:
                    self._candidate = (lan, now)  # wait: a flapping link must not restart the mesh
                elif now - self._candidate[1] >= STABLE_SECONDS and now - self._last_start >= RESTART_GAP:
                    self._candidate = None
                    self.restarts += 1
                    self._start_locked(lan)
                return
            self._candidate = None
            service = self.service
            if service is not None:
                if callable(getattr(service, "request_recovery", None)):
                    import cast_mesh
                    cast_mesh.recover(self.host, service)  # its own backoff, as on the desktop
            elif not self._asked or now - self._last_start >= RESTART_GAP:
                # Never started, or off/failed: ask again at most once a minute (the
                # consent read is cast_mesh's; mesh_enabled false keeps it a no-op).
                self._start_locked(lan)

    def _push_loop(self, scope: task_runtime.Scope) -> None:
        import cast_mesh
        while not scope.wait(self._interval):
            discovered = None
            if self._discovered is not None:
                try:
                    discovered = self._discovered()
                except Exception as exc:  # noqa: BLE001 - discovery is optional for the mesh
                    import error_log
                    error_log.log_throttled("mesh-discovery-feed",
                                            f"Mesh discovery feed failed: {type(exc).__name__}",
                                            code="discovery.cleanup_failed")
            # Snapshots come from the room's own locks; push_clients never raises.
            cast_mesh.push_clients(self.host, discovered=discovered or ((), ()))
            self._observe_peers(scope)

    def _observe_peers(self, scope: task_runtime.Scope) -> None:
        """Hand the live peer list to the house library, off this loop, one at a time."""
        library = getattr(self.host, "_mesh_library", None)
        peers_now = getattr(getattr(self._presence, "peers", None), "snapshot", None)
        if library is None or peers_now is None:
            return
        if self._observing is not None and not self._observing.done():
            return                                # a slow peer poll is still running
        try:
            peers = list(peers_now() or [])
        except Exception as exc:  # noqa: BLE001 - peer discovery is optional for the library
            import error_log
            error_log.log_throttled("mesh-library-peers", f"Room peers unavailable: {type(exc).__name__}",
                                    code="discovery.cleanup_failed")
            return
        self._observing = task_runtime.shared().submit(
            "network", scope, lambda _scope: library.observe_peers(peers))

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._scope is not None:
                self._scope.cancel()
            if not self._asked:
                return
        import cast_mesh
        cast_mesh.stop(self.host)
