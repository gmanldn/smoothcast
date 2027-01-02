"""One TV app controlling another: play this, pause, seek, volume, a message on the picture.

Any signed-in person may control any app, the room's own rule for shared controls; no app is ever
the host, so the room's guest volume limit applies. The words sent are the reference server's.
"""
from __future__ import annotations

from typing import Any

import tv_apps_browse
import tv_apps_http
import tv_apps_library
import tv_apps_lists
import volume_ceiling
from tv_apps_http import HttpError, Request, Response, empty

NOBODY = "0" * 32                               # the reference server names no sender for messages
MAX_ITEMS = 500
TOO_LOUD = "Only the host can turn it up further"
PLAYS = {name.lower(): name for name in ("PlayNow", "PlayNext", "PlayLast", "PlayInstantMix", "PlayShuffle")}
STATES = {name.lower(): name for name in ("Stop", "Pause", "Unpause", "NextTrack", "PreviousTrack", "Seek", "Rewind",
                                          "FastForward", "PlayPause")}
COMMANDS = {name.lower(): name for name in (
    "MoveUp", "MoveDown", "MoveLeft", "MoveRight", "PageUp", "PageDown", "PreviousLetter", "NextLetter", "ToggleOsd",
    "ToggleContextMenu", "Select", "Back", "TakeScreenshot", "SendKey", "SendString", "GoHome", "GoToSettings",
    "VolumeUp", "VolumeDown", "Mute", "Unmute", "ToggleMute", "SetVolume", "SetAudioStreamIndex",
    "SetSubtitleStreamIndex", "ToggleFullscreen", "DisplayContent", "GoToSearch", "DisplayMessage", "SetRepeatMode",
    "ChannelUp", "ChannelDown", "Guide", "ToggleStats", "PlayMediaSource", "PlayTrailers", "SetShuffleQueue",
    "PlayState", "PlayNext", "ToggleOsdMenu", "Play", "SetMaxStreamingBitrate", "SetPlaybackOrder")}


def play(sessions: Any, session_id: str, item_ids: list[str], *, by: str = NOBODY, command: str = "PlayNow",
         start: float = 0.0, **more: Any) -> bool:
    """Start films on an app. True when the instruction reached it, not when it plays."""
    data: dict[str, Any] = {"ItemIds": item_ids}
    if start > 0:
        data["StartPositionTicks"] = round(start * 10_000_000)
    return sessions.send(session_id, "Play", {**data, "PlayCommand": command, "ControllingUserId": by, **more})


def steer(sessions: Any, session_id: str, command: str, *, by: str = NOBODY, seek: float | None = None) -> bool:
    data: dict[str, Any] = {"Command": command}
    if seek is not None:
        data["SeekPositionTicks"] = round(seek * 10_000_000)
    return sessions.send(session_id, "Playstate", {**data, "ControllingUserId": by})


def tell(sessions: Any, session_id: str, name: str, arguments: dict[str, str] | None = None, *, by: str = NOBODY) -> bool:
    return sessions.send(session_id, "GeneralCommand",
                         {"Name": name, "ControllingUserId": by, "Arguments": arguments or {}})


# -- routes ------------------------------------------------------------------
def _target(service: Any, request: Request) -> str:
    live = service.sessions.get(request.args["id"])
    if live is None or not live.listed:
        raise HttpError(404)
    service.sessions.note(request.session)
    return live.session.id


def _one_of(known: dict[str, str], value: object) -> str:
    found = known.get(str(value).lower())
    if found is None:
        raise HttpError(400)
    return found


def _play(service: Any, request: Request) -> Response:
    target, command = _target(service, request), _one_of(PLAYS, request.q("playCommand"))
    wanted = request.q_list("itemIds")[:MAX_ITEMS]
    tree = tv_apps_lists.lay(service, request.session.user.id)
    found = [item for value in wanted if (item := tree.items.get(tv_apps_library.clean_id(value)))]
    if not found or len(found) < len(wanted):
        raise HttpError(400)
    # As the real server does: the other app is told the files to play, never the series, album or list they are in.
    items = [file for item in found for file in (
        tv_apps_browse.like(tree, item) if command == "PlayInstantMix" else _files(tree, item))]
    if not items:                               # an empty list
        raise HttpError(400)
    asked = request.q_int("startIndex")
    more = {name: value for name, value in (
        ("SubtitleStreamIndex", request.q_int("subtitleStreamIndex")),
        ("AudioStreamIndex", request.q_int("audioStreamIndex")),
        ("MediaSourceId", request.q("mediaSourceId") or None), ("StartIndex", asked))
        if value is not None}
    if len(found) == 1 and found[0].kind == "Episode":     # one episode means "from here on", as apps expect
        items = _onwards(service.library, items[0])
    first = min(max(0, asked or 0), max(0, len(items) - MAX_ITEMS))
    if asked and first:                         # a long list is cut around where it starts
        more["StartIndex"] = asked - first
    ids = [item.id for item in items[first:first + MAX_ITEMS]]
    if command == "PlayShuffle":                # the order is settled here; apps only ever see "PlayNow"
        import random
        random.shuffle(ids)
    if command in ("PlayShuffle", "PlayInstantMix"):
        command = "PlayNow"
    start = max(0, min(request.q_int("startPositionTicks") or 0, 1 << 50)) / 10_000_000
    play(service.sessions, target, ids, by=request.session.user.id, command=command, start=start, **more)
    return empty()


def _files(tree: tv_apps_library.Snapshot, item: tv_apps_library.Item) -> list[tv_apps_library.Item]:
    if item.kind == "MusicArtist" and not tree.children.get(item.id):       # a guest on other people's albums
        named = tv_apps_library.same(item.name)
        return [song for song in tree.listed if any(tv_apps_library.same(one) == named for one in song.artists)
                and song.kind == "Audio"]
    return list(tree.files(item))


def _onwards(library: Any, episode: tv_apps_library.Item) -> list[tv_apps_library.Item]:
    season = library.item(episode.parent)
    series = library.item(season.parent) if season else None
    if series is None or series.kind != "Series":
        return [episode]
    ids = [found for part in library.children(series) for found in library.children(part)]
    place = next((at for at, found in enumerate(ids) if found.id == episode.id), None)
    return [episode] if place is None else ids[place:place + MAX_ITEMS]


def _steer(service: Any, request: Request) -> Response:
    target, command = _target(service, request), _one_of(STATES, request.args["command"])
    ticks = request.q_int("seekPositionTicks")
    if command == "Seek" and (ticks is None or not 0 <= ticks < 1 << 50):
        raise HttpError(400)
    steer(service.sessions, target, command, by=request.session.user.id,
          seek=None if command != "Seek" or ticks is None else ticks / 10_000_000)
    return empty()


def _command(service: Any, request: Request) -> Response:
    told = request.json()
    target, name = _target(service, request), _one_of(COMMANDS, request.args.get("command") or told.get("Name"))
    given = told.get("Arguments")
    arguments = {str(key)[:64]: str(value)[:4096] for key, value in list(given.items())[:32]
                 if value is not None} if isinstance(given, dict) else {}
    if name in ("SetVolume", "VolumeUp"):
        arguments = _volume(service, target, name, arguments)
    tell(service.sessions, target, name, arguments, by=request.session.user.id)
    return empty()


def _volume(service: Any, target: str, name: str, arguments: dict[str, str]) -> dict[str, str]:
    """The room's guest limit. An app's own level is known only from what it last reported."""
    live = service.sessions.get(target)
    now = live.playing.report.get("VolumeLevel") if live and live.playing else None
    if name == "VolumeUp":                      # one step, whose size only the app knows
        if now is not None and now >= volume_ceiling.GUEST_LIMIT:
            raise HttpError(403, TOO_LOUD)
        return arguments
    try:
        asked = max(0, min(100, int(arguments["Volume"])))
    except (KeyError, ValueError):
        raise HttpError(400) from None
    allowed = volume_ceiling.guest_percent(asked, now)
    if allowed is None:
        raise HttpError(403, TOO_LOUD)
    return {**arguments, "Volume": str(allowed)}


def _message(service: Any, request: Request) -> Response:
    told, target = request.json(), _target(service, request)
    text = told.get("Text")
    if not isinstance(text, str) or not text.strip():
        raise HttpError(400)
    arguments = {"Header": str(told.get("Header") or "Message from Server")[:200], "Text": text[:1000]}
    if type(told.get("TimeoutMs")) is int:
        arguments["TimeoutMs"] = str(told["TimeoutMs"])
    tell(service.sessions, target, "DisplayMessage", arguments)
    return empty()


def _show(service: Any, request: Request) -> Response:
    target = _target(service, request)          # a list of this person's own is theirs to show, another's is not
    item = tv_apps_lists.lay(service, request.session.user.id).items.get(tv_apps_library.clean_id(request.q("itemId")))
    if item is None:
        raise HttpError(400)
    tell(service.sessions, target, "DisplayContent", {
        "ItemId": tv_apps_library.clean_id(item.id), "ItemName": request.q("itemName") or item.name,
        "ItemType": request.q("itemType") or item.kind})
    return empty()


def register(router: tv_apps_http.Router) -> None:
    router.add("POST", "/Sessions/{id}/Playing", _play)
    router.add("POST", "/Sessions/{id}/Playing/{command}", _steer)
    router.add("POST", "/Sessions/{id}/Command", _command)
    router.add("POST", "/Sessions/{id}/Command/{command}", _command)
    router.add("POST", "/Sessions/{id}/System/{command}", _command)
    router.add("POST", "/Sessions/{id}/Message", _message)
    router.add("POST", "/Sessions/{id}/Viewing", _show)
