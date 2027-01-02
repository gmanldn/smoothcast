"""A queued film's own subtitles for the browser players: ``/api/media/<item>?subtitles=…``.

Whoever may play the film may read its subtitles, guests included. The path is the one the queue's
owner resolved; the request only names a track from the list it was given.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re

import portal_local_preview_http
import portal_media
import portal_server_films
import portal_screens

LOADED_BYTES = 5 * 1024 * 1024
KINDS = {"srt": "subrip", "vtt": "webvtt", "ass": "ass", "ssa": "ssa"}
MADE = "made"        # the words speech recognition heard in the film; only when someone had it transcribed
_TRACK = re.compile(r"in\d{1,5}|cc[1-4]|by[0-9a-f]{16}(?:-\d{1,3})?")


def _wishes(handler) -> tuple[str, tuple[str, ...]]:
    """The room's subtitle setting and languages; the ordinary ones when they cannot be read."""
    from settings import SubtitleSettings
    values = handler.server.dispatch("settings_shared_read", {})
    chosen = SubtitleSettings.from_config(values if isinstance(values, dict) else {})
    return chosen.mode, chosen.preferred_languages


def _made(film: Path, sound: str) -> dict | None:
    """The transcript of the film as it stands, for a player that plays its soundtrack number ``sound``."""
    import transcript_track  # first use, as above
    return transcript_track.rows(film, int(sound))


def _made_row(made: dict) -> dict:
    """In the list like any other, but it never comes on by itself: a machine may have misheard."""
    label = "Made by speech recognition" + (f", from {made['soundtrack']}" if made["soundtrack"] else "")
    return {"id": MADE, "label": label, "language": made["language"], "default": False, "forced": False, "beside": False, "kind": "words"}


def _seconds(said: str) -> float | None:
    """A moment in the film, or None for anything that is not one."""
    return float(said) if re.fullmatch(r"\d{1,6}(?:\.\d{1,3})?", said) else None


def serve(handler, path: str, query: dict[str, list[str]], *, head: bool) -> None:
    import film_subtitles  # first use: keep it off the start-up import path
    asked, encoding = query["subtitles"][0], (query.get("encoding") or [""])[0]
    form = (query.get("as") or [""])[0]
    sound, known = (query.get("sound") or ["0"])[0], (query.get("known") or [""])[0]
    at = _seconds((query.get("at") or ["0"])[0])
    if (set(query) - {"subtitles", "encoding", "as", "at", "sound", "known"} or form not in ("", "vtt", "pictures") or at is None
            or any(len(values) != 1 for values in query.values()) or head
            or not (asked == "list" or asked == MADE or _TRACK.fullmatch(asked))
            or not re.fullmatch(r"\d{1,2}", sound) or not re.fullmatch(r"\d{0,30}", known) or (encoding and encoding not in film_subtitles.ENCODINGS)):
        raise portal_media.MediaError(400, "Invalid subtitle request")
    film = Path(path)
    if portal_screens.media_kind(film.suffix) != "video":
        raise portal_media.MediaError(415, "Only films have subtitles")
    # Taking a track out reads the whole film, so another site's link must not be able to start it.
    if not portal_local_preview_http._confirmed(handler):
        raise portal_media.MediaError(403, "Subtitles need this page's own session")
    made = _made(film, sound) if asked in ("list", MADE) else None
    if asked == MADE:
        if made is None:
            raise portal_media.MediaError(404, "The transcript of this film is no longer there")
        said = {"growing": made["growing"], "revision": str(made["revision"])}      # as text: a page counts only to 2**53
        handler._send(200, {"ok": True, **said, **({} if known == said["revision"] else {"cues": made["cues"]})})
        return
    films = portal_server_films.subtitles(handler, path) or handler.server.local_renditions.subtitles()
    if films is None:
        raise portal_media.MediaError(503, "The room is closing")
    try:
        if asked != "list":
            if form == "pictures":
                drawn = films.pictures(film, asked, encoding, at)
                if drawn is not None:
                    handler._send(200, b'{"ok":true,' + drawn[1:], content_type="application/json; charset=utf-8")
                    return
            cues = films.cues(film, asked, encoding) if form != "pictures" else None
            if cues is not None and form == "vtt":
                handler._send(200, {"ok": True, "text": film_subtitles.webvtt(json.loads(cues))})
                return
            if cues is not None:
                handler._send(200, b'{"ok":true,"cues":' + cues + b"}", content_type="application/json; charset=utf-8")
                return
        else:
            rows = films.tracks(film)
            if rows is not None:
                handler._send(200, {"ok": True, "tracks": [*rows, *([_made_row(made)] if made else [])],
                                    "first": film_subtitles.first_choice(rows, *_wishes(handler)),
                                    "encodings": film_subtitles.ENCODING_NAMES, "unread": film_subtitles.unread(rows)})
                return
    except film_subtitles.SubtitlesUnavailable as exc:
        raise portal_media.MediaError(404, exc.message) from None
    handler._send(202, {"ok": True, "state": "working"})


def loaded(handler) -> None:
    """The words of a subtitle file loaded into a player that cannot read it by itself. Nothing is kept."""
    import film_subtitles
    try:
        body = handler._body(max_bytes=LOADED_BYTES * 4 // 3 + 1024)
        rows = _rows(body)
    except film_subtitles.SubtitlesUnavailable as exc:
        handler._error(422, exc.message, code="subtitle.unreadable")
    except ValueError:
        handler._error(400, "That subtitle file could not be read. Choose it again.", code="subtitle.unreadable")
    except Exception as exc:  # noqa: BLE001 - only the page server's own refusals; anything else goes on up
        status = getattr(exc, "status", None)
        if status not in (400, 413):
            raise
        handler._error(status, "That subtitle file is too large. The limit is 5 MB." if status == 413
                       else "That subtitle file could not be read. Choose it again.", code="subtitle.unreadable")
    else:
        handler._send(200, {"ok": True, "text": film_subtitles.webvtt(rows), "encodings": film_subtitles.ENCODING_NAMES})


def _rows(body: dict) -> list[list]:
    import film_subtitles
    kind, encoding, data = body.get("kind"), body.get("encoding", ""), body.get("data")
    if not (isinstance(kind, str) and isinstance(encoding, str) and isinstance(data, str)) or set(body) - {"kind", "encoding", "data"}:
        raise ValueError("fields")
    if kind not in KINDS or (encoding and encoding not in film_subtitles.ENCODINGS):
        raise ValueError("fields")
    return film_subtitles.loaded(base64.b64decode(data, validate=True), KINDS[kind], encoding)
