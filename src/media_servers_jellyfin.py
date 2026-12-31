"""Jellyfin and Emby: sign in, list films, and steer the apps signed in to that server (#493).

Written from Jellyfin's published API description and the answers of a real Jellyfin 12.4 and Emby
4.10. Only requests both servers answer alike are used, so one module serves both; Quick Connect is
Jellyfin's alone.
"""
from __future__ import annotations

import re
from typing import Any

import media_servers_http as web
import version
from media_servers_http import Copy, Film, Player, Server, ServerError, Words

TICKS = 10_000_000
DEFAULT_PORT = 8096
ACTIONS = {"pause": "Pause", "resume": "Unpause", "stop": "Stop", "next": "NextTrack"}
_PART = re.compile(r"[0-9A-Za-z_-]{1,64}")
_CONTAINERS = {"mp4": ".mp4", "m4v": ".mp4", "mov": ".mov", "mkv": ".mkv", "matroska": ".mkv", "webm": ".webm",
               "avi": ".avi", "ts": ".ts", "mpegts": ".ts", "m2ts": ".ts", "wmv": ".wmv", "asf": ".wmv",
               "flv": ".flv", "mpg": ".mpg", "mpeg": ".mpg", "vob": ".mpg", "3gp": ".3gp", "ogv": ".ogv", "ogg": ".ogv"}
_KINDS = {"Movie": "film", "Episode": "episode", "Series": "show"}


def _headers(device: str, token: str = "") -> dict[str, str]:
    pairs = [("Client", "SmoothCast"), ("Device", "SmoothCast room"), ("DeviceId", device),
             ("Version", version.__version__)]
    if token:
        pairs.append(("Token", token))
    return {"Authorization": "MediaBrowser " + ", ".join(f'{key}="{value}"' for key, value in pairs)}


def _get(server: Server, path: str, **query: Any) -> Any:
    return web.call_json(server.base, "GET", path, query, headers=_headers(server.device, server.token))


def _post(server: Server, path: str, body: dict | None = None, **query: Any) -> None:
    web.call(server.base, "POST", path, query, body=body, headers=_headers(server.device, server.token))


# -- signing in ------------------------------------------------------------------------------------
def identify(base: str) -> tuple[str, str]:
    """``(kind, name)`` of the server at *base*."""
    info = web.call_json(base, "GET", "/System/Info/Public")
    if not isinstance(info, dict) or not info.get("Id") or not info.get("Version"):
        raise ServerError("That address answered, but not as Jellyfin or Emby does.")
    kind = "jellyfin" if str(info.get("ProductName") or "").startswith("Jellyfin") else "emby"
    return kind, web.text(info.get("ServerName"), 60) or kind.title()


def _signed_in(answer: Any) -> tuple[str, str]:
    user = answer.get("User") if isinstance(answer, dict) else None
    token = answer.get("AccessToken") if isinstance(answer, dict) else None
    uid = user.get("Id") if isinstance(user, dict) else None
    if not isinstance(token, str) or not web.ID.fullmatch(token) or not isinstance(uid, str) \
            or not web.ID.fullmatch(uid):
        raise ServerError("That server's sign-in answer could not be read.")
    return uid, token


def sign_in(base: str, device: str, name: str, password: str) -> tuple[str, str]:
    """``(user id, token)``. The password is sent once and kept nowhere."""
    try:
        return _signed_in(web.call_json(base, "POST", "/Users/AuthenticateByName",
                                        body={"Username": name, "Pw": password}, headers=_headers(device)))
    except ServerError as exc:
        if exc.status == 403:
            raise ServerError("That name and password did not match.", status=400) from None
        raise


def quick_start(base: str, device: str) -> tuple[str, str]:
    """``(code to type into a signed-in app, secret that collects the answer)``."""
    try:
        answer = web.call_json(base, "POST", "/QuickConnect/Initiate", headers=_headers(device))
    except ServerError as exc:
        if exc.down:
            raise
        raise ServerError("Quick Connect is not available on that server. Use a name and password.") from None
    code, secret = (answer.get("Code"), answer.get("Secret")) if isinstance(answer, dict) else (None, None)
    if not isinstance(code, str) or not web.ID.fullmatch(code) or not isinstance(secret, str) or not secret:
        raise ServerError("That server's Quick Connect answer could not be read.")
    return code, secret


def quick_finish(base: str, device: str, secret: str) -> tuple[str, str] | None:
    """The sign-in once somebody has typed the code; None until then."""
    state = web.call_json(base, "GET", "/QuickConnect/Connect", {"secret": secret}, headers=_headers(device))
    if not isinstance(state, dict) or state.get("Authenticated") is not True:
        return None
    return _signed_in(web.call_json(base, "POST", "/Users/AuthenticateWithQuickConnect",
                                    body={"Secret": secret}, headers=_headers(device)))


def sign_out(server: Server) -> None:
    _post(server, "/Sessions/Logout")


# -- films -----------------------------------------------------------------------------------------
def _film(row: Any) -> Film | None:
    if not isinstance(row, dict) or row.get("Type") not in _KINDS or not web.ID.fullmatch(str(row.get("Id"))):
        return None
    seen = row["UserData"] if isinstance(row.get("UserData"), dict) else {}
    tags = row.get("ImageTags")
    return Film(str(row["Id"]), _KINDS[row["Type"]], web.text(row.get("Name")) or "Untitled",
                year=web.number(row.get("ProductionYear")), duration=_seconds(row.get("RunTimeTicks")),
                position=_seconds(seen.get("PlaybackPositionTicks")), played=seen.get("Played") is True,
                show=web.text(row.get("SeriesName")), season=web.number(row.get("ParentIndexNumber")),
                episode=web.number(row.get("IndexNumber")), poster=isinstance(tags, dict) and "Primary" in tags)


def _seconds(ticks: object) -> float:
    return ticks / TICKS if type(ticks) is int and ticks > 0 else 0.0


def _films(server: Server, start: int, limit: int, **query: Any) -> tuple[list[Film], bool]:
    """One page, and whether there is more."""
    answer = _get(server, "/Items", userId=server.user, recursive="true", startIndex=start, limit=limit + 1,
                  enableImageTypes="Primary", imageTypeLimit=1, enableTotalRecordCount="false",
                  fields="ProductionYear", **query)      # Emby leaves the year out unless asked
    rows = answer.get("Items") if isinstance(answer, dict) else None
    if not isinstance(rows, list):
        raise ServerError("That server's list could not be read.")
    return [film for row in rows[:limit] if (film := _film(row))], len(rows) > limit


def search(server: Server, words: str, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, start, limit, searchTerm=words, includeItemTypes="Movie,Series,Episode")


def everything(server: Server, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, start, limit, includeItemTypes="Movie,Series", sortBy="SortName")


def latest(server: Server, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, start, limit, includeItemTypes="Movie", sortBy="DateCreated,SortName",
                  sortOrder="Descending")


def unfinished(server: Server, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, start, limit, includeItemTypes="Movie,Episode", filters="IsResumable",
                  sortBy="DatePlayed", sortOrder="Descending")


def episodes(server: Server, show: str, start: int, limit: int) -> tuple[list[Film], bool]:
    return _films(server, start, limit, parentId=web.film_id(show), includeItemTypes="Episode",
                  sortBy="ParentIndexNumber,IndexNumber,SortName")


def film(server: Server, ident: str) -> Film:
    """That one film or episode as this account may see it; an error for anything else."""
    return _one(server, ident)[0]


def _one(server: Server, ident: str) -> tuple[Film, dict]:
    answer = _get(server, "/Items", userId=server.user, ids=web.film_id(ident), recursive="true", limit=1,
                  fields="ProductionYear,MediaSources")
    rows = answer.get("Items") if isinstance(answer, dict) else None
    row = rows[0] if isinstance(rows, list) and rows else None
    found = _film(row)
    if found is None or row is None or found.kind == "show" or found.id != ident:
        raise ServerError("That server does not have this film any more.", status=404)
    return found, row


# -- playing the film's own file through the room ----------------------------------------------------
def copy(server: Server, ident: str) -> Copy:
    found, row = _one(server, ident)
    parts = row.get("MediaSources")
    part = parts[0] if isinstance(parts, list) and parts and isinstance(parts[0], dict) else {}
    names = str(part.get("Container") or "").lower().split(",")
    suffix = next((_CONTAINERS[name] for name in names if name in _CONTAINERS), "")
    if not suffix or not _PART.fullmatch(str(part.get("Id"))):
        raise ServerError("SmoothCast cannot play this file. Use Play on a TV app to start it on one of that server's own apps.",
                          status=415)
    streams = part.get("MediaStreams")
    return Copy(found, part["Id"], suffix, tuple(
        Words(row["Index"], web.text(row.get("Language"), 12), web.text(row.get("Title"), 80),
              row.get("IsDefault") is True, row.get("IsForced") is True, row.get("IsHearingImpaired") is True)
        for row in (streams if isinstance(streams, list) else [])[:200]
        if isinstance(row, dict) and row.get("Type") == "Subtitle" and row.get("IsTextSubtitleStream") is True
        and web.number(row.get("Index")) is not None))


def piece(server: Server, of: Copy, first: int, count: int, timeout: float) -> tuple[bytes, int]:
    return web.piece(server.base, f"/Videos/{web.film_id(of.film.id)}/stream", {"static": "true", "mediaSourceId": of.part},
                     first, count, headers=_headers(server.device, server.token), timeout=timeout)


def words(server: Server, of: Copy, number: int, timeout: float) -> bytes:
    """One subtitle track as SRT; the server takes it out of the film when it is inside."""
    return web.call(server.base, "GET", f"/Videos/{web.film_id(of.film.id)}/{of.part}/Subtitles/{int(number)}/Stream.srt",
                    headers=_headers(server.device, server.token), timeout=timeout)


def report(server: Server, of: Copy, play: str, event: str, position: float, paused: bool) -> None:
    """Tell the server how far the film is: *event* is start, progress or stop. "Played" is its own decision."""
    path = {"start": "", "progress": "/Progress", "stop": "/Stopped"}[event]
    _post(server, "/Sessions/Playing" + path, {
        "ItemId": of.film.id, "MediaSourceId": of.part, "PlaySessionId": play, "CanSeek": True, "IsPaused": paused,
        "PositionTicks": int(position * TICKS), "PlayMethod": "DirectStream"})


def poster(server: Server, ident: str) -> tuple[bytes, str]:
    return web.image(web.call(server.base, "GET", f"/Items/{web.film_id(ident)}/Images/Primary",
                              {"maxHeight": 330, "quality": 85}, limit=web.MAX_IMAGE,
                              headers={**_headers(server.device, server.token), "Accept": "image/*"}))


# -- the apps signed in to it ----------------------------------------------------------------------
def players(server: Server) -> list[Player]:
    """Connected apps that play video and that this account may steer, by the server's own rule."""
    answer = _get(server, "/Sessions", controllableByUserId=server.user)
    found = []
    for row in answer if isinstance(answer, list) else []:
        if not isinstance(row, dict) or row.get("SupportsRemoteControl") is not True \
                or "Video" not in (row.get("PlayableMediaTypes") or []) \
                or not web.ID.fullmatch(str(row.get("Id"))):
            continue
        now = row["NowPlayingItem"] if isinstance(row.get("NowPlayingItem"), dict) else {}
        state = row["PlayState"] if isinstance(row.get("PlayState"), dict) else {}
        found.append(Player(str(row["Id"]), web.text(row.get("DeviceName"), 60) or "An app",
                            web.text(row.get("Client"), 60), film=web.text(now.get("Id")),
                            title=web.text(now.get("Name")), show=web.text(now.get("SeriesName")),
                            position=_seconds(state.get("PositionTicks")),
                            duration=_seconds(now.get("RunTimeTicks")), paused=state.get("IsPaused") is True))
    return found


def play(server: Server, player: str, ident: str, start: float) -> None:
    _post(server, f"/Sessions/{web.film_id(player)}/Playing", playCommand="PlayNow",
          itemIds=web.film_id(ident), startPositionTicks=int(start * TICKS))


def steer(server: Server, player: str, action: str, value: float = 0.0) -> None:
    path = f"/Sessions/{web.film_id(player)}/Playing/"
    if action == "seek":
        _post(server, path + "Seek", seekPositionTicks=int(value * TICKS))
    else:
        _post(server, path + ACTIONS[action])
