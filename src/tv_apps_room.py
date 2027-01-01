"""Signed-in Jellyfin apps as places to play, in the room's own list of screens.

The room's rules decide who may do what; this turns its orders into the apps' remote control, and
what the apps report into the state people see. An app fetches films through its own library, so
only files in a shared folder can be played, and no path or library ID reaches a page of the room.
"""
from __future__ import annotations

import threading
import unicodedata
from typing import Any

import error_log
import media_index
import portal_media
import portal_screens
import portal_screens_http
import server_films
import task_runtime
import tv_apps_library
import tv_apps_remote
from portal_screens import Screen, ScreenError
from tv_apps_sessions import Playing

KEY = "tv-app:"
START_WITHIN = 30.0                             # a slow TV on a slow disk; longer means it will not
NOT_SHARED = ("This file is not in a shared library folder, so a Jellyfin app cannot open it. "
              "Share its folder in Settings and wait for the scan, or play it on the main TV.")
NOT_THERE = "That Jellyfin app is not connected. Open it on the TV, then press Play again."
NOT_STARTED = "The app did not start playing. Look at the TV, then press Play again."
NOT_PLAYABLE = "The app could not play this file. Try it on the main TV."


class RoomApps:
    """The registry's ``Apps``: ``rows`` and ``refresh`` run under its lock, the rest never does."""

    def __init__(self, service: Any, server: Any) -> None:
        self._service, self._sessions, self._server = service, service.sessions, server
        self._sending = threading.Lock()        # two people's orders arrive in the order they were accepted
        self._scope = task_runtime.shared().scope()
        self._sessions.on_report.append(self._heard)
        server.screens.apps = self

    def close(self) -> None:
        self._server.screens.apps = None
        self._scope.cancel()

    # -- what the room sees ------------------------------------------------
    def rows(self) -> list[tuple[str, str, bool]]:
        return [(KEY + live.session.id, _printable(live.session.device or live.session.client),
                 self._sessions.controllable(live)) for live in self._sessions.listing()]

    def refresh(self, screen: Screen, now: float) -> None:
        held, live = screen.app, self._sessions.get(screen.owner_key[len(KEY):])
        playing = live.playing if live is not None else None
        if held is None:
            return
        if held.started and playing is not None and playing.item.id == held.media:
            screen.state, screen.error = "paused" if playing.paused else "playing", ""
            screen.position = self._sessions.position(playing)
            screen.duration = playing.duration or screen.duration
        elif held.media:
            if not held.started and now - held.ordered > START_WITHIN:
                screen.state, screen.error = "error", NOT_STARTED
        elif playing is not None:               # chosen on the TV itself: busy, and not the room's business
            screen.let_go()
            screen.state = "paused" if playing.paused else "playing"
        elif not screen.item and screen.state != "error":
            screen.state = "idle"
        volume = playing.report.get("VolumeLevel") if playing is not None else None
        if type(volume) is int and 0 <= volume <= 100:
            screen.volume, screen.volume_known = volume, True

    # -- what the room orders ----------------------------------------------
    def find(self, path: str, screen: Screen) -> str:
        """The library item to play for a queued file. Matched by content, so a copy will do."""
        if reason := server_films.refusal(path, where="This app, signed in to SmoothCast,"):
            raise ScreenError(415, reason)
        key = media_index.content_key(path)
        item = self._service.library.item(tv_apps_library.file_id(key)) if key else None
        if item is None or self._service.library.path(item) is None:
            raise ScreenError(415, NOT_SHARED)
        live = self._sessions.get(screen.owner_key[len(KEY):])
        kind = "Audio" if portal_screens.media_kind(portal_media.safe_suffix(path)) == "audio" else "Video"
        if live is not None and kind not in live.capabilities["PlayableMediaTypes"]:
            raise ScreenError(415, f"That app does not play {'music' if kind == 'Audio' else 'video'}. "
                                   "Choose something else, or play it on the main TV.")
        return item.id

    def deliver(self, screen_id: str) -> None:
        screen = self._server.screens.get(screen_id)
        if screen is None or screen.app is None:
            return
        session = screen.owner_key[len(KEY):]
        with self._sending:
            for order in self._server.screens.take(screen_id):
                if not self._send(session, order):
                    self._server.screens.with_app(screen.owner_key, lambda row: _failed(row, NOT_THERE))
                    raise ScreenError(409, NOT_THERE)

    def _send(self, session: str, order: dict) -> bool:
        kind = order["kind"]
        if kind == "play":
            return tv_apps_remote.play(self._sessions, session, [order["media"]], start=order["start"])
        if kind == "seek":
            return tv_apps_remote.steer(self._sessions, session, "Seek", seek=order["value"])
        if kind == "volume":
            return tv_apps_remote.tell(self._sessions, session, "SetVolume", {"Volume": str(order["value"])})
        return tv_apps_remote.steer(self._sessions, session,
                                    {"pause": "Pause", "resume": "Unpause", "stop": "Stop"}[kind])

    # -- what the apps report ------------------------------------------------
    def _heard(self, session: str, kind: str, playing: Playing) -> None:
        if kind == "progress":
            return
        live = self._sessions.get(session)
        connected = live is not None and self._sessions.controllable(live)
        ended = self._server.screens.with_app(
            KEY + session, lambda screen: _started(screen, playing) if kind == "start" else
            _stopped(screen, playing, connected))
        if ended is not None and task_runtime.shared().submit(
                "network", self._scope, lambda _scope: self._next(*ended)) is None:
            error_log.log(error_log.site_tag("other") + "TV apps: the next queue item was not started; shutting down")

    def _next(self, screen_id: str, item: str, play_seq: int) -> None:
        portal_screens_http.advance(self._server, screen_id, item, play_seq)


def _printable(name: str) -> str:
    """Without control, direction and invisible characters: the app may call itself anything."""
    return "".join(c for c in name if unicodedata.category(c)[0] != "C")


def _failed(screen: Screen, why: str) -> None:
    screen.let_go()
    screen.state, screen.error = "error", why


def _started(screen: Screen, playing: Playing) -> None:
    held = screen.app
    if held is None or not held.media:
        return
    if playing.item.id == held.media:
        held.started = True
    elif held.started:                          # somebody chose another film on the TV
        screen.let_go()


def _stopped(screen: Screen, playing: Playing, connected: bool) -> tuple[str, str, int] | None:
    """The finished queue item, when the queue should move on. Before ``started``, the app is only
    clearing away what it played earlier."""
    held = screen.app
    if held is None or not held.started or playing.item.id != held.media:
        return None
    left = playing.duration - playing.position
    if playing.report.get("Failed") is True:
        _failed(screen, NOT_PLAYABLE)
    elif connected and playing.duration > 0 and left <= max(1.0, min(10.0, playing.duration / 50)):
        screen.app = portal_screens.AppPlay()
        screen.state, screen.position = "ended", playing.duration
        return (screen.id, screen.item, screen.play_seq) if screen.follow else None
    else:                                       # stopped on the TV, or the app vanished: the queue waits
        screen.let_go()
    return None
