"""SmoothCast as a server for the Jellyfin apps people already have on their TVs and phones.

``TvApps`` owns the listener and the parts behind it; ``start`` is the only entry point the room
uses. Off unless the host turns it on. Every route module exposes ``register(router)``.
"""
from __future__ import annotations

import functools
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import error_log
import paths
import settings
import task_runtime
import tv_apps_auth
import tv_apps_http
import tv_apps_store

DEFAULT_PORT = 8096                             # what every Jellyfin app tries first


def router() -> tv_apps_http.Router:
    import tv_apps_browse
    import tv_apps_playback
    import tv_apps_sessions
    import tv_apps_system
    table = tv_apps_http.Router()
    for module in (tv_apps_system, tv_apps_browse, tv_apps_playback, tv_apps_sessions):
        module.register(table)
    return table


class TvApps:
    """What the route handlers are given as ``service``."""

    def __init__(self, address: tuple[str, int], state: Path, indexer: Callable[[], Any], *,
                 check_pin: Callable[[str, str], bool], pin_required: Callable[[], bool] = lambda: True,
                 room_name: Callable[[], str] = lambda: "SmoothCast") -> None:
        import tv_apps_discovery
        import tv_apps_library
        import tv_apps_playback
        import tv_apps_room
        import tv_apps_sessions
        self.store = tv_apps_store.Store(state / "tv-apps.sqlite3")
        self.server_id = self.store.meta("server_id", lambda: secrets.token_hex(16))
        self.auth = tv_apps_auth.Auth(self.store, check_pin, pin_required)
        self.room_name = room_name
        self.library = tv_apps_library.Library(indexer)
        self.playback = tv_apps_playback.Playback(self)
        self.sessions = tv_apps_sessions.Sessions(self)
        self.auth.on_revoke.append(self.sessions.close_all)
        try:
            self.server = tv_apps_http.TvAppsServer(address, router(), self)
        except OSError:                          # the port is taken: give the database back
            self.playback.close()
            self.store.close()
            raise
        self.port = int(self.server.server_address[1])
        self.discovery: tv_apps_discovery.Discovery | None = None
        self.room: tv_apps_room.RoomApps | None = None      # set when there is a room to play from

    def start(self) -> None:
        runtime = task_runtime.shared()
        if runtime.spawn_daemon("tv-apps", runtime.scope(), functools.partial(_serve, self.server),
                                thread_name="sc-tv-apps") is None:
            self.close(serving=False)
            raise RuntimeError("task runtime is shut down; TV apps not started")
        import tv_apps_discovery
        self.discovery = tv_apps_discovery.start(self)

    def address_for(self, peer: str) -> str | None:
        import tv_apps_discovery
        return tv_apps_discovery.address_to_type(self, peer)

    def close(self, *, serving: bool = True) -> None:
        if self.discovery is not None:
            self.discovery.close()
        if self.room is not None:
            self.room.close()
        self.sessions.close_all()
        self.playback.close()
        if serving:
            self.server.shutdown()
        self.server.server_close()
        self.store.close()


def attach(hosted: Any, env: Mapping[str, str]) -> TvApps | None:
    """Start beside the room in *hosted*, which has checked ``settings.tv_apps_wanted``.

    A busy port or an unreadable database must never stop the room: it is logged, and None returned.
    """
    room = hosted.server
    port = env.get("SMOOTHCAST_TV_APPS_PORT", "").strip()
    try:
        service = TvApps((str(room.server_address[0]), int(port) if port.isdigit() else DEFAULT_PORT),
                         paths.state_dir(), lambda: getattr(hosted.host, "_library_indexer", None),
                         check_pin=room.pin_allowed, pin_required=lambda: room.pin_required,
                         room_name=lambda: settings.RoomSettings.from_config(hosted.host.cfg).name)
        service.start()
        import tv_apps_room
        service.room = tv_apps_room.RoomApps(service, room)
        room.tv_apps = service                   # where the room's own pages find it; None while off
        return service
    except (OSError, RuntimeError, sqlite3.Error):
        error_log.log(error_log.site_tag("other") + "TV apps could not start; the room is unaffected",
                      exc_info=True, code="runtime.background_job_failed")
        return None


def _serve(server: tv_apps_http.TvAppsServer, _scope: object) -> None:
    server.serve_forever(poll_interval=0.1)
