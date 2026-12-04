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
from types import SimpleNamespace

import task_runtime

PUSH_SECONDS = 1.0  # the desktop's portal activity timer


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
    """

    def __init__(self, host, server, *, name: str, port: int, bind_ip: str,
                 interval: float = PUSH_SECONDS) -> None:
        self.host = host
        self.server = server
        self.address = mesh_address(bind_ip)
        self._interval = interval
        self._scope: task_runtime.Scope | None = None
        # The desktop Portal fields cast_mesh reads; the room server is the shared one.
        host._portal = SimpleNamespace(server=server, name=name, port=port,
                                       uploads=server.uploads, room=server.room)
        for attr in ("devices", "dlna_devices"):     # no Cast/DLNA scan lists in the daemon yet
            if not hasattr(host, attr):
                setattr(host, attr, [])

    @property
    def service(self):
        return getattr(self.host, "_mesh", None)

    def start(self) -> bool:
        """Start the mesh when the address allows it; returns whether a start was asked."""
        if self.address is None:
            return False
        import cast_mesh
        cast_mesh.start(self.host, self.address)
        runtime = task_runtime.shared()
        scope = self._scope = runtime.scope()
        if runtime.spawn_daemon("mesh-clients", scope, self._push_loop,
                                thread_name="sc-core-mesh-clients") is None:
            scope.cancel()
        return True

    def _push_loop(self, scope: task_runtime.Scope) -> None:
        import cast_mesh
        while not scope.wait(self._interval):
            # Snapshots come from the room's own locks; push_clients never raises.
            cast_mesh.push_clients(self.host)

    def close(self) -> None:
        if self._scope is not None:
            self._scope.cancel()
        if self.address is None:
            return
        import cast_mesh
        cast_mesh.stop(self.host)
