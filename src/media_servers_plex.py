"""Plex: list a server's films and play them through the room (#493).

Written from the answers of a real, unclaimed Plex Media Server 1.43.6 on loopback. That server needs
no account for callers it lets in by itself; any other needs a token, which the host pastes. Starting a
film on Plex's own apps goes through Plex's cloud, so it is not offered.
"""
from __future__ import annotations

import re
from typing import Any

import media_servers_http as web
import version
from media_servers_http import Copy, Film, Player, Server, ServerError, Words

DEFAULT_PORT = 32400
_PART = re.compile(r"/library/parts/\d{1,18}/\d{1,18}/file\.[0-9A-Za-z]{1,8}")
_TOKEN = re.compile(r"[!-~]{0,2000}")
_WORDS = {"srt": "subrip", "ass": "ass", "ssa": "ass", "vtt": "webvtt"}     # it sends the file as it is
_KINDS = {"movie": "film", "episode": "episode", "show": "show"}
NO_APPS = "SmoothCast cannot start films on Plex's own apps. Add it to Up Next and play it on a room screen."


def _headers(device: str, token: str = "", **more: str) -> dict[str, str]:
    return {"X-Plex-Client-Identifier": device, "X-Plex-Product": "SmoothCast", "X-Plex-Version": version.__version__,
            "X-Plex-Device-Name": "SmoothCast room", **({"X-Plex-Token": token} if token else {}), **more}


def _get(server: Server, path: str, **query: Any) -> dict:
    return _box(web.call_json(server.base, "GET", path, query, headers=_headers(server.device, server.token)))


def _box(answer: Any) -> dict:
    box = answer.get("MediaContainer") if isinstance(answer, dict) else None
    if not isinstance(box, dict):
        raise ServerError("That server's answer could not be read.")
    return box


# -- signing in ------------------------------------------------------------------------------------
def sign_in(base: str, device: str, token: str) -> tuple[str, str]:
    """``(name, token)`` once the server lets this token, or this computer without one, see its films."""
    if not _TOKEN.fullmatch(token):
        raise ServerError("That is not a Plex token.", status=400)
    try:
        known = _box(web.call_json(base, "GET", "/identity")).get("machineIdentifier")
    except ServerError as exc:
        if exc.down:
            raise
        known = None
    if not known:
        raise ServerError("That address answered, but not as Plex does.")
    try:
        name = _box(web.call_json(base, "GET", "/", headers=_headers(device, token))).get("friendlyName")
        _box(web.call_json(base, "GET", "/library/sections", headers=_headers(device, token)))
    except ServerError as exc:
        if exc.status == 403:
            raise ServerError("That Plex server did not accept this token." if token else
                              "That Plex server wants a token. Paste one and try again.", status=400) from None
        raise
    return web.text(name, 60) or "Plex", token


def sign_out(server: Server) -> None:
    """Nothing to end: the token belongs to the host's own Plex sign-in."""


# -- films -----------------------------------------------------------------------------------------
def _film(row: Any) -> Film | None:
    if not isinstance(row, dict) or str(row.get("type")) not in _KINDS or not _number(row.get("ratingKey")):
        return None
    episode = row["type"] == "episode"
    return Film(row["ratingKey"], _KINDS[row["type"]], web.text(row.get("title")) or "Untitled",
                year=web.number(row.get("year")), duration=_seconds(row.get("duration")),
                position=_seconds(row.get("viewOffset")), played=bool(web.number(row.get("viewCount"))),
                show=web.text(row.get("grandparentTitle")) if episode else "",
                season=web.number(row.get("parentIndex")) if episode else None,
                episode=web.number(row.get("index")) if episode else None, poster=isinstance(row.get("thumb"), str))


def _number(value: object) -> bool:
    return isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18


def _seconds(milliseconds: object) -> float:
    return milliseconds / 1000 if type(milliseconds) is int and milliseconds > 0 else 0.0


def _films(server: Server, path: str, start: int, limit: int, **query: Any) -> tuple[list[Film], bool]:
    """One page, and whether there is more."""
    box = _get(server, path, **query, **{"X-Plex-Container-Start": start, "X-Plex-Container-Size": limit})
    rows, total = box.get("Metadata", []), web.number(box.get("totalSize"))
    if not isinstance(rows, list):
        raise ServerError("That server's list could not be read.")
    return [film for row in rows[:limit] if (film := _film(row))], (total or 0) > start + limit


def search(server: Server, words: str, start: int, limit: int) -> tuple[list[Film], bool]:
    """Plex cannot start a search further down, so the whole of it up to this page is asked for."""
    end = min(start + limit, 200)
    found = _get(server, "/library/search", query=words, limit=end + 1, searchTypes="movies,tv").get("SearchResult", [])
    keys = [row["Metadata"]["ratingKey"] for row in (found if isinstance(found, list) else [])
            if isinstance(row, dict) and _film(row.get("Metadata"))]
    if not keys[start:end]:
        return [], False
    rows = _get(server, "/library/metadata/" + ",".join(keys[start:end])).get("Metadata")    # these know how far it was seen
    return [film for row in (rows if isinstance(rows, list) else [])[:limit] if (film := _film(row))], len(keys) > end


def everything(server: Server, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, "/library/all", start, limit, type="1,2", sort="titleSort")


def latest(server: Server, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, "/library/all", start, limit, type=1, sort="addedAt:desc")


def unfinished(server: Server, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, "/hubs/continueWatching/items", start, limit)


def episodes(server: Server, show: str, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, f"/library/metadata/{_key(show)}/allLeaves", start, limit)


def _key(ident: str) -> str:
    if not _number(ident):
        raise ServerError("That film is not valid.", status=400)
    return ident


def film(server: Server, ident: str) -> Film:
    return _one(server, ident)[0]


def _one(server: Server, ident: str) -> tuple[Film, dict]:
    rows = _get(server, "/library/metadata/" + _key(ident)).get("Metadata")
    row = rows[0] if isinstance(rows, list) and rows else None
    found = _film(row)
    if found is None or row is None or found.kind == "show" or found.id != ident:
        raise ServerError("That server does not have this film any more.", status=404)
    return found, row


# -- playing the film's own file through the room ----------------------------------------------------
def copy(server: Server, ident: str) -> Copy:
    """The first version of the film that is one file of a kind the room can read."""
    found, row = _one(server, ident)
    versions = row.get("Media")
    for version_ in versions if isinstance(versions, list) else []:
        parts = version_.get("Part") if isinstance(version_, dict) else None
        part = parts[0] if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict) else {}
        suffix = web.suffix(str(part.get("container") or ""))
        if suffix and _PART.fullmatch(str(part.get("key"))):
            streams = part.get("Stream")
            return Copy(found, part["key"], suffix, tuple(
                Words(stream["id"], web.text(stream.get("languageTag"), 12), web.text(stream.get("title"), 80),
                      stream.get("default") is True, stream.get("forced") is True, stream.get("hearingImpaired") is True,
                      _WORDS[stream["codec"]])
                for stream in (streams if isinstance(streams, list) else [])[:200]
                if isinstance(stream, dict) and stream.get("streamType") == 3 and str(stream.get("codec")) in _WORDS
                and type(stream.get("id")) is int and stream["id"] >= 0
                and stream.get("key") == f"/library/streams/{stream['id']}"))      # those inside the film it keeps to itself
    raise ServerError("SmoothCast cannot play this file. Open it in the Plex app instead.", status=415)


def piece(server: Server, of: Copy, first: int, count: int, timeout: float) -> tuple[bytes, int]:
    return web.piece(server.base, of.part, {}, first, count, headers=_headers(server.device, server.token),
                     timeout=timeout)


def words(server: Server, of: Copy, number: int, timeout: float) -> bytes:
    return web.call(server.base, "GET", f"/library/streams/{int(number)}",
                    headers={**_headers(server.device, server.token), "Accept": "*/*"}, timeout=timeout)


def report(server: Server, of: Copy, play: str, event: str, position: float, paused: bool) -> None:
    """Tell the server how far the film is. It keeps no place in the first minute, and "played" is its own decision."""
    state = "stopped" if event == "stop" else "paused" if paused else "playing"
    web.call(server.base, "GET", "/:/timeline", {
        "ratingKey": of.film.id, "key": f"/library/metadata/{of.film.id}", "state": state,
        "time": int(position * 1000), "duration": int(of.film.duration * 1000)},
        headers=_headers(server.device, server.token, **{"X-Plex-Session-Identifier": play}))


def poster(server: Server, ident: str) -> tuple[bytes, str]:
    return web.image(web.call(server.base, "GET", "/photo/:/transcode",
                              {"url": f"/library/metadata/{_key(ident)}/thumb", "width": 220, "height": 330, "minSize": 1},
                              limit=web.MAX_IMAGE,
                              headers={**_headers(server.device, server.token), "Accept": "image/*"}))


# -- its own apps ----------------------------------------------------------------------------------
def players(server: Server) -> list[Player]:
    return []


def play(server: Server, player: str, ident: str, start: float) -> None:
    raise ServerError(NO_APPS, status=409)


def steer(server: Server, player: str, action: str, value: float = 0.0) -> None:
    raise ServerError(NO_APPS, status=409)
