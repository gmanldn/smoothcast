"""A queued film's own subtitles for the browser players: ``/api/media/<item>?subtitles=…``.

Whoever may play the film may read its subtitles, guests included. The path is the one the queue's
owner resolved; the request only names a track from the list it was given.
"""
from __future__ import annotations

from pathlib import Path
import re

import portal_local_preview_http
import portal_media
import portal_screens

_TRACK = re.compile(r"in\d{1,5}|by[0-9a-f]{16}")


def _wishes(handler) -> tuple[str, tuple[str, ...]]:
    """The room's subtitle setting and languages; the ordinary ones when they cannot be read."""
    from settings import SubtitleSettings
    values = handler.server.dispatch("settings_shared_read", {})
    chosen = SubtitleSettings.from_config(values if isinstance(values, dict) else {})
    return chosen.mode, chosen.preferred_languages


def serve(handler, path: str, query: dict[str, list[str]], *, head: bool) -> None:
    import film_subtitles  # first use: keep it off the start-up import path
    asked, encoding = query["subtitles"][0], (query.get("encoding") or [""])[0]
    if (set(query) - {"subtitles", "encoding"} or any(len(values) != 1 for values in query.values()) or head
            or not (asked == "list" or _TRACK.fullmatch(asked)) or (encoding and encoding not in film_subtitles.ENCODINGS)):
        raise portal_media.MediaError(400, "Invalid subtitle request")
    film = Path(path)
    if portal_screens.media_kind(film.suffix) != "video":
        raise portal_media.MediaError(415, "Only films have subtitles")
    # Taking a track out reads the whole film, so another site's link must not be able to start it.
    if not portal_local_preview_http._confirmed(handler):
        raise portal_media.MediaError(403, "Subtitles need this page's own session")
    films = handler.server.local_renditions.subtitles()
    if films is None:
        raise portal_media.MediaError(503, "The room is closing")
    try:
        if asked != "list":
            cues = films.cues(film, asked, encoding)
            if cues is not None:
                handler._send(200, b'{"ok":true,"cues":' + cues + b"}", content_type="application/json; charset=utf-8")
                return
        else:
            rows = films.tracks(film)
            if rows is not None:
                handler._send(200, {"ok": True, "tracks": rows, "first": film_subtitles.first_choice(rows, *_wishes(handler)),
                                    "encodings": film_subtitles.ENCODING_NAMES})
                return
    except film_subtitles.SubtitlesUnavailable as exc:
        raise portal_media.MediaError(404, str(exc)) from None
    handler._send(202, {"ok": True, "state": "working"})
