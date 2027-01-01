"""Room routes for the media servers a home already runs (#493).

Guests search and list films, choose an app signed in to that server, and steer what the room
started. Only the host connects or removes a server. No reply here carries a sign-in token, and
guests are never told a server's address.
"""
from __future__ import annotations

import math
import threading
from urllib.parse import parse_qs, urlsplit

import media_servers
from media_servers_http import ServerError
from portal_errors import PortalRequestError

_CREATE = threading.Lock()
QUERY_MAX = 100
_ACTIVITY = {"pause": "screen_pause", "resume": "screen_play", "stop": "screen_stop", "next": "next", "seek": "seek"}


def service(server) -> media_servers.MediaServers:
    with _CREATE:
        found = getattr(server, "media_servers", None)
        if found is None:
            found = server.media_servers = media_servers.MediaServers()
        screens = getattr(server, "screens", None)
        if screens is not None and screens.watch is None:
            screens.watch = lambda *said: found.here.watch(*said)
    return found


def _fail(handler, exc: ServerError) -> None:
    # A 401 or 403 would read as the guest's own room session ending or being refused.
    return _error(handler, 502 if exc.status in (401, 403) else exc.status, str(exc))


def _error(handler, status: int, message: str) -> None:
    return handler._error(status, message, code="app.save_failed" if status == 503 else
                          "portal.server_unavailable" if status >= 500 else "portal.server_request")


def films(handler, body: dict) -> None:
    query, offset = body.get("q", ""), body.get("offset", 0)
    if not isinstance(query, str) or len(query) > QUERY_MAX or type(offset) is not int:
        return _error(handler, 400, "Type a film or show to look for.")
    try:
        found = service(handler.server).films(" ".join(query.split()), str(body.get("list")), offset,
                                              body.get("server"), body.get("show"))
    except ServerError as exc:
        return _fail(handler, exc)
    return handler._send(200, {"ok": True, **found})


def players(handler, body: dict) -> None:
    try:
        return handler._send(200, {"ok": True, "players": service(handler.server).players(body.get("server"))})
    except ServerError as exc:
        return _fail(handler, exc)


def play(handler, body: dict) -> None:
    """Start a film on an app, or steer one the room started there."""
    servers, action = service(handler.server), body.get("action", "play")
    value = body.get("value")
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)
                              or not 0 <= value <= 24 * 3600):
        return _error(handler, 400, "That time is not valid.")
    if action == "seek" and value is None:
        return _error(handler, 400, "Choose a time to move to.")
    try:
        if action == "play":
            message = servers.play(body.get("server"), body.get("film"), body.get("player"),
                                   value, body.get("replace") is True)
        else:
            servers.steer(body.get("server"), body.get("player"), action, float(value or 0))
            message = "Sent."
    except ServerError as exc:
        return _fail(handler, exc)
    room, participant = handler.server.room, handler.server.session_participant(handler._cookie_token())
    if participant is not None:
        room.record(participant, "action", {"action": _ACTIVITY.get(action, "screen_play"), "outcome": "accepted"})
    return handler._send(202, {"ok": True, "message": message})


def queue(handler, body: dict) -> None:
    """Put a server's film in Up Next, for the room's own screens."""
    start, who = body.get("start"), handler._cookie_token() or ""
    if start is not None and (type(start) is not int or start != 0):
        return _error(handler, 400, "Only the start can be chosen here.")
    try:
        found = service(handler.server).here.choose(body.get("server"), body.get("film"), start == 0)
        message = handler.server.dispatch("queue_server_film", {
            **found, "_portal_auth_key": handler.server._session_key(who)})
    except ServerError as exc:
        return _fail(handler, exc)
    except PortalRequestError as exc:
        return handler._exception_error(exc)
    participant = handler.server.session_participant(who)
    if participant is not None:
        handler.server.room.record(participant, "action", {"action": "queue_add_key", "outcome": "accepted"})
    return handler._send(200, {"ok": True, "message": str(message)})


def progress(handler, body: dict) -> None:
    """How far a film of a server is on the phone or computer that plays it by itself."""
    play, state, position = body.get("play"), body.get("state"), body.get("position")
    if (type(play) is not int or not 0 < play < 2**31 or state not in ("playing", "paused", "ended", "error", "idle")
            or not isinstance(body.get("item"), str) or not isinstance(position, (int, float))
            or isinstance(position, bool) or not 0 <= position <= 7 * 86400):
        return _error(handler, 400, "That position is not valid.")
    who = handler.server._session_key(handler._cookie_token() or "")
    lost = service(handler.server).here.watch(f"{who}:{play}", play, body["item"], state, float(position), 0.0)
    return handler._send(200, {"ok": True, "lost": lost})


def settings(handler, body: dict) -> None:
    """Host only (the route needs room:host): list, sign in, sign in by code, remove."""
    servers, op = service(handler.server), body.get("op", "list")
    extra: dict = {}
    try:
        if op == "add" and body.get("kind") == "plex":
            servers.add_plex(body.get("address"), body.get("password"))
        elif op == "add":
            servers.add(body.get("address"), body.get("name"), body.get("password"))
        elif op == "code":
            extra["ticket"], extra["code"] = servers.quick_start(body.get("address"))
        elif op == "check":
            extra["connected"] = servers.quick_finish(body.get("ticket"))
        elif op == "remove":
            servers.remove(body.get("server"))
        elif op != "list":
            return _error(handler, 400, "Unknown media server action.")
        return handler._send(200, {"ok": True, **extra, "servers": servers.for_host()})
    except ServerError as exc:
        return _fail(handler, exc)
    except OSError:
        return _error(handler, 503, "Could not save the connection on this computer.")


def poster(handler) -> None:
    """``GET /api/libraries/servers/poster?server=&film=``: the picture, fetched by the room itself."""
    try:
        fields = parse_qs(urlsplit(handler.path).query, max_num_fields=2)
        data, mime = service(handler.server).poster((fields.get("server") or [""])[0], (fields.get("film") or [""])[0])
    except ValueError:
        return _error(handler, 400, "That picture is not valid.")
    except ServerError as exc:
        return _fail(handler, exc)
    return handler._send(200, data, content_type=mime)


POSTS = {"media_server_films": films, "media_server_players": players, "media_server_play": play,
         "media_server_queue": queue, "media_server_progress": progress, "media_server_settings": settings}
