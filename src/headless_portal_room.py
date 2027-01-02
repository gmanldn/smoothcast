"""Side services around the windowless core's bound portal server (#3488, split as in #3094).

``start`` brings up what ``portal.Portal`` and ``cast_portal`` give the desktop
room, in the same order: YouTube/magnet links, shared library folders, the
serving thread (owned by ``task_runtime``, #696), mDNS presence with the house
entry name, then the house mesh that reuses that name. ``HostedPortal.close``
stops them in reverse.
"""
from __future__ import annotations

import functools
import os
import threading
from collections.abc import Mapping
from typing import Any

import headless_library
import headless_links
import headless_mesh
import portal
import room_presence
import settings
import task_runtime


_TV_APPS = threading.Lock()                     # one start or stop of the TV apps at a time


def _serve(srv: Any, _scope: object) -> None:
    srv.serve_forever(poll_interval=0.1)


def start(hosted, uploads_root) -> None:
    """Attach links, library, serve thread, presence and mesh to *hosted* (a ``HostedPortal``)."""
    host, server = hosted.host, hosted.server
    owner = host.owner
    hosted.links = headless_links.DaemonLinks(
        server, uploads_root, host.cfg,  # downloads yield to our own cast only (#10113)
        playback=lambda: owner.bound_port() if owner.own_playback() else None)
    hosted.links.attach()
    hosted.library = headless_library.DaemonLibrary(host)
    hosted.library.attach()
    runtime = task_runtime.shared()
    hosted.thread = runtime.spawn_daemon(
        "core-portal", runtime.scope(), functools.partial(_serve, server),
        thread_name="sc-core-portal")
    if hosted.thread is None:  # runtime already shut down: never leave a bound, unserved socket
        hosted.links.close()
        hosted.library.close()
        for mirror in hosted.loopback:  # never served: close, never shutdown() (it would wait)
            mirror.server_close()
        server.server_close()
        raise RuntimeError("task runtime is shut down; portal not started")
    for mirror in list(hosted.loopback):  # the same room on 127.0.0.1 and ::1 (#4075)
        if runtime.spawn_daemon("core-portal-loopback", runtime.scope(),
                                functools.partial(_serve, mirror),
                                thread_name="sc-core-portal-loopback") is None:
            hosted.loopback.remove(mirror)
            mirror.server_close()
    bind_ip = server.server_address[0]
    hosted.presence = room_presence.RoomPresence(server, bind_ip, hosted.port)
    hosted.presence.start()
    host._entry_name = hosted.presence.entry  # one house-name claim: the mesh reuses it (cast_mesh)
    hosted.mesh = headless_mesh.DaemonMesh(host, server, name=portal.friendly_name(),
                                           port=hosted.port, bind_ip=bind_ip, presence=hosted.presence,
                                           discovered=host.receivers.discovered)
    hosted.mesh.start()
    import portal_plex_move
    portal_plex_move.tidy()  # a Plex database left by a room that crashed (#10591)
    if settings.https_wanted(host.cfg, os.environ):
        import portal_https  # loaded only when on, like the TV apps below
        hosted.secure = portal_https.attach(hosted, os.environ)
    host._follow_tv_apps = functools.partial(follow_tv_apps, hosted, os.environ)
    host._follow_tv_apps()


def follow_tv_apps(hosted, env: Mapping[str, str]) -> None:
    """Start or stop answering Jellyfin apps, as the setting now says; a closing room always stops."""
    with _TV_APPS:
        wanted = not hosted.host._closing and settings.tv_apps_wanted(hosted.host.cfg, env)
        if wanted and hosted.tv_apps is None:
            import tv_apps  # loaded only when on: the daemon's start-up pays nothing for it
            hosted.tv_apps = tv_apps.attach(hosted, env)
        elif not wanted:
            service, hosted.tv_apps = hosted.tv_apps, None
            hosted.server.tv_apps, hosted.server.tv_apps_trouble = None, ""
            if service is not None:
                service.close()
