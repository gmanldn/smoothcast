"""Playing a film on a TV app: what it may have (PlaybackInfo) and the file itself.

A stream address must work in players that send no header, so the apps put their sign-in in the
address. The reference server lets plain files out with no sign-in at all; here such a request
must at least carry the play session id a signed-in app was given for that same film. Android TV
sends no such id, but does send the film's tag: so the tag in an answer about playing is that id.
"""
from __future__ import annotations

import collections
import re
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import language_prefs
import tv_apps_convert
import tv_apps_decide
import tv_apps_hls
import tv_apps_http as web
import tv_apps_media
import tv_apps_store
import tv_apps_subtitles
from tv_apps_library import Item, clean_id

MAX_PLAYS = 256
PLAY_SECONDS = 24 * 3600.0                      # after its last use a play session id opens nothing
TYPES = {"mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/quicktime", "mkv": "video/x-matroska",
         "webm": "video/webm", "ts": "video/mp2t", "avi": "video/x-msvideo", "wmv": "video/x-ms-wmv",
         "flv": "video/x-flv", "mpeg": "video/mpeg", "mpg": "video/mpeg", "ogv": "video/ogg", "3gp": "video/3gpp",
         "mp3": "audio/mpeg", "m4a": "audio/mp4", "m4b": "audio/mp4", "aac": "audio/aac", "flac": "audio/flac",
         "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "wav": "audio/wav", "mka": "audio/x-matroska",
         "aiff": "audio/aiff", "wma": "audio/x-ms-wma"}


@dataclass(frozen=True)
class _Speech:
    """A track as ``language_prefs`` wants to see it."""
    index: int
    language: str
    default: bool
    title: str = ""
    forced: bool = False


def _speech(track: tv_apps_media.Track) -> _Speech:
    return _Speech(track.index, track.info.get("Language", ""), track.info["IsDefault"], track.info.get("Title", ""),
                   track.info["IsForced"])


@dataclass
class Play:
    item: str
    token: str                                  # checked again on each use: signing out ends the play
    used: float


class Playback:
    """Play session ids handed out, and the conversions behind them."""

    def __init__(self, service: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.service, self._clock = service, clock
        self._lock = threading.Lock()
        self._plays: collections.OrderedDict[str, Play] = collections.OrderedDict()
        self.texts = tv_apps_subtitles.Texts()
        self.conversions = tv_apps_convert.Conversions(self.texts.stage)

    def begin(self, item: str, token: str) -> str:
        play_id = secrets.token_hex(16)
        with self._lock:
            self._plays[play_id] = Play(item, token, self._clock())
            while len(self._plays) > MAX_PLAYS:
                self._plays.popitem(last=False)
        return play_id

    def allowed(self, request: web.Request, item: str) -> bool:
        """Signed in, or holding the id of a play a still signed-in app began for this item."""
        if request.session is not None:
            return True
        play_id = request.q("playsessionid") or request.q("tag")
        with self._lock:
            play = self._plays.get(play_id)
            if play is None or play.item != item or self._clock() - play.used > PLAY_SECONDS:
                return False
        if self.service.store.token(play.token) is None:
            self.stopped(play_id)
            return False
        with self._lock:
            play.used = self._clock()
            if play_id in self._plays:
                self._plays.move_to_end(play_id)
        return True

    def stopped(self, play_id: str, session_id: str | None = None) -> None:
        """The app is done with this play; with a session id, only if that sign-in began it."""
        with self._lock:
            play = self._plays.get(play_id)
            owner = tv_apps_store.digest(play.token)[:32] if play else session_id
            if owner is None or session_id not in (None, owner):
                return
            self._plays.pop(play_id, None)
        self.conversions.stop(f"{owner}:{play_id}")

    def close(self) -> None:
        with self._lock:
            self._plays.clear()
        self.conversions.close()
        self.texts.close()


def register(router: web.Router) -> None:
    router.add("POST", "/Items/{id}/PlaybackInfo", playback_info)
    router.add("GET", "/Items/{id}/PlaybackInfo", playback_info)
    for kind in ("Videos", "Audio"):            # checked in the handler: see Playback.allowed
        router.add("GET", f"/{kind}/{{id}}/stream", stream, auth=False)
        router.add("GET", f"/{kind}/{{id}}/stream.{{container}}", stream, auth=False)
    router.add("GET", "/Audio/{id}/universal", universal)
    router.add("GET", "/Items/{id}/Download", download)
    router.add("GET", "/Items/{id}/File", original)
    router.add("DELETE", "/Videos/ActiveEncodings", stop_encoding)
    router.add("POST", "/Videos/ActiveEncodings/Delete", stop_encoding)
    tv_apps_hls.register(router)
    tv_apps_subtitles.register(router)


def find(service: Any, request: web.Request) -> tuple[Item, Path]:
    item = service.library.item(request.args.get("id"))
    path = service.library.path(item) if item else None
    if item is None or path is None:
        raise web.HttpError(404, "This is no longer in the library")
    return item, path


def _index(value: object) -> int | None:
    try:
        return int(str(value))
    except ValueError:
        return None


def _wanted(request: web.Request) -> dict[str, Any]:
    """The body, with the older query form filling what it leaves out."""
    body = request.json()
    for name in ("MaxStreamingBitrate", "AudioStreamIndex", "SubtitleStreamIndex", "StartTimeTicks", "MaxAudioChannels"):
        if body.get(name) is None and request.q(name):
            body[name] = request.q(name)
    for name in ("EnableDirectPlay", "EnableTranscoding", "AllowVideoStreamCopy", "AllowAudioStreamCopy",
                 "AlwaysBurnInSubtitleWhenTranscoding"):
        if body.get(name) is None and request.q_bool(name) is not None:
            body[name] = request.q_bool(name)
    return body


def choose_tracks(service: Any, user_id: str, item: Item, found: tv_apps_media.Media,
                  body: dict[str, Any]) -> tuple[int | None, int | None]:
    """What the app asked for, else what this person last used here, else the languages set in the app, else
    the house's, else the file's own. -1 is a person's choice of no subtitles, None is nothing to choose."""
    wishes = service.store.pref(user_id, "configuration")
    kept = service.store.play(user_id, item.saved_as)
    prefs = language_prefs.load(str(found.path) if found.path else None)
    sound = [t for t in found.tracks if t.kind == "Audio"]
    texts = [t for t in found.tracks if t.kind == "Subtitle"]
    asked = (_index(body.get("AudioStreamIndex")), kept.audio if wishes.get("RememberAudioSelections", True) else None)
    audio = next((found.track(n, "Audio") for n in asked if n is not None and found.track(n, "Audio")), None)
    if audio is None and not wishes.get("AudioLanguagePreference") and wishes.get("PlayDefaultAudioTrack", True):
        liked = language_prefs.choose_audio([_speech(t) for t in sound], prefs)
        audio = found.track(liked.index, "Audio") if liked else None
    audio = audio or tv_apps_decide.usual_audio(sound, wishes)
    heard = audio.index if audio else None
    for number in (_index(body.get("SubtitleStreamIndex")),
                   kept.subtitle if wishes.get("RememberSubtitleSelections", True) else None):
        if number is not None and (number == -1 or found.track(number, "Subtitle")):
            return heard, number
    if wishes.get("SubtitleMode", "Default") == "Default" and not wishes.get("SubtitleLanguagePreference"):
        choice = language_prefs.choose_subtitle([_speech(t) for t in texts], prefs, _speech(audio) if audio else None)
        if choice.decided:
            return heard, choice.track.index if choice.track else -1
    usual = tv_apps_decide.usual_subtitle(texts, audio, wishes)
    return heard, usual.index if usual else None


def chosen(service: Any, user_id: str, item: Item, found: tv_apps_media.Media) -> dict[str, int]:
    """The tracks an app's item page shows as chosen, for the item's MediaSourceInfo."""
    audio, subtitle = choose_tracks(service, user_id, item, found, {})
    return {name: value for name, value in (("DefaultAudioStreamIndex", audio), ("DefaultSubtitleStreamIndex", subtitle))
            if value is not None}


def playback_info(service: Any, request: web.Request) -> web.Response:
    item, _path = find(service, request)
    body = _wanted(request)
    source_id = str(body.get("MediaSourceId") or request.q("mediasourceid")).replace("-", "").lower()
    play_id = service.playback.begin(item.id, request.app()["token"])
    if source_id and source_id != item.id:
        return web.reply({"MediaSources": [], "PlaySessionId": play_id, "ErrorCode": "NoCompatibleStream"})
    found = tv_apps_media.media(service, item)
    audio, subtitle = choose_tracks(service, request.session.user.id, item, found, body)
    choice = tv_apps_decide.decide(found, body, audio, subtitle)
    if choice.reasons == ["SubtitleCodecNotSupported"] and choice.target is None \
            and _index(body.get("SubtitleStreamIndex")) != subtitle:
        subtitle = -1                           # nobody asked for it, and the film without it is better than nothing
        choice = tv_apps_decide.decide(found, body, audio, subtitle)
    source = {**found.source, "ETag": play_id}  # see the top: Android TV shows nothing else when it asks for the file
    source["SupportsDirectPlay"] = source["SupportsDirectStream"] = choice.direct
    target = choice.target or {}
    source["SupportsTranscoding"] = choice.target is not None
    if choice.target is not None:
        source["TranscodingUrl"] = tv_apps_hls.address(found, item.id, choice, body, request.app()["deviceid"],
                                                       request.app()["token"], play_id)
        source["TranscodingSubProtocol"] = str(target.get("Protocol") or "http").lower()
        source["TranscodingContainer"] = str(target.get("Container") or "ts").lower().split(",")[0]
    for name, value in (("DefaultAudioStreamIndex", audio), ("DefaultSubtitleStreamIndex", subtitle)):
        if value is not None:
            source[name] = value
    if choice.direct or choice.target is not None:
        source["MediaStreams"] = [{**t.info, **_delivery(item.id, t, choice, request.app()["token"])} for t in found.tracks]
    source["MediaAttachments"] = [{**font, "DeliveryUrl": tv_apps_subtitles.font_address(
        item.id, tv_apps_hls.dashed(item.id), font["Index"], request.app()["token"])} for font in source["MediaAttachments"]]
    answer: dict[str, Any] = {"MediaSources": [source], "PlaySessionId": play_id}
    if not (source["SupportsDirectPlay"] or source["SupportsTranscoding"]):
        answer["ErrorCode"] = "NoCompatibleStream"
    return web.reply(answer)


def _delivery(item_id: str, track: tv_apps_media.Track, choice: tv_apps_decide.Decision, token: str) -> dict[str, Any]:
    """How the app gets a subtitle: from its own copy of the film, from an address, or in the picture."""
    way, kind = choice.delivery.get(track.index, ("", ""))
    if not way:
        return {}
    if way != "External":
        return {"DeliveryMethod": way}
    return {"DeliveryMethod": way, "IsExternalUrl": False,
            "DeliveryUrl": tv_apps_subtitles.address(item_id, tv_apps_hls.dashed(item_id), track.index, kind, token)}


def send_file(found: tv_apps_media.Media, headers: dict[str, str] | None = None) -> web.Response:
    kind = TYPES.get(str(found.source["Container"]), "application/octet-stream")
    if found.first("Audio") and found.first("Video") is None and kind.startswith("video/"):    # not when unknown yet
        kind = "audio/" + kind.partition("/")[2]
    return web.Response(content_type=kind, file=found.path, headers=headers or {})


def stream(service: Any, request: web.Request) -> web.Response:
    if not service.playback.allowed(request, clean_id(request.args["id"])):
        raise web.HttpError(401)
    item, _path = find(service, request)
    if not request.q_bool("static"):
        container = request.args.get("container") or request.q("container") or "ts"
        if container.lower() not in TYPES:
            raise web.HttpError(400)
        if request.session is None:             # a play id opens the file, not this computer's processor
            raise web.HttpError(401)
        return tv_apps_hls.straight(service, request, container.lower(), TYPES[container.lower()])
    return send_file(tv_apps_media.media(service, item, deep=False))


def _plays_as_is(found: tv_apps_media.Media, wanted: str) -> bool:
    """``wanted`` is the app's list: containers, each with an optional ``|codec``."""
    sound = found.first("Audio")
    for offer in filter(None, (part.strip() for part in wanted.split(","))):
        container, _, codecs = offer.partition("|")
        if tv_apps_decide.holds(container, str(found.source["Container"])) \
                and (not codecs or (sound and tv_apps_decide.listed(codecs, sound.codec))):
            return True
    return not wanted


def universal(service: Any, request: web.Request) -> web.Response:
    """Music: the file when the app can play it, else converted to what it says it takes."""
    item, _path = find(service, request)
    found = tv_apps_media.media(service, item)
    limit = request.q_int("maxstreamingbitrate") or tv_apps_decide.PLENTY
    if _plays_as_is(found, ",".join(request.query.get("container", ()))) and found.source["Bitrate"] <= limit:
        return send_file(found)
    container = request.q("transcodingcontainer", "mp3").lower()
    if request.q("transcodingprotocol").lower() == "hls":
        request.query["segmentcontainer"] = [container if container == "ts" else "mp4"]
        item_id = tv_apps_hls.dashed(item.id)
        return web.Response(302, headers={"Location": f"/Audio/{item_id}/master.m3u8?{tv_apps_hls.query(request)}"})
    if container not in TYPES:
        raise web.HttpError(400)
    return tv_apps_hls.straight(service, request, container, TYPES[container])


def original(service: Any, request: web.Request) -> web.Response:
    item, _path = find(service, request)
    return send_file(tv_apps_media.media(service, item, deep=False))


def download(service: Any, request: web.Request) -> web.Response:
    item, path = find(service, request)
    plain = re.sub(r'[^A-Za-z0-9 ._()\[\]-]', "_", path.name)
    quoted = urllib.parse.quote(path.name.encode("utf-8", "surrogatepass"), safe="")
    return send_file(tv_apps_media.media(service, item, deep=False), {
        "Content-Disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quoted}"})


def stop_encoding(service: Any, request: web.Request) -> web.Response:
    service.playback.stopped(request.q("playsessionid"), request.session.id)
    return web.empty()
