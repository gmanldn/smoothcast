"""Session-bound opaque choices for the room's audio and subtitle controls."""
from __future__ import annotations

import portal_tracks
import track_choices


def _rows(media, media_matches: bool, kind: str) -> list[dict]:
    values = (portal_tracks.audio_tracks(media, media_matches) if kind == "audio"
              else portal_tracks.subtitle_tracks(media, media_matches))
    streams = getattr(media, "audio_streams" if kind == "audio" else "subtitle_tracks", ())
    by_index = {getattr(stream, "index", None): stream for stream in streams}
    rows = []
    for value in values:
        stream = by_index.get(value["index"])
        rows.append({"kind": kind, "index": value["index"], "language": value["label"],
                     "codec": getattr(stream, "codec", ""),
                     "forced": bool(getattr(stream, "forced", False))})
    return rows


def choices(media, media_matches: bool, *, media_key: str, generation: str,
            audio_selected: int = -1, subtitle_selected: int = -1) -> dict:
    rows = _rows(media, media_matches, "audio") + _rows(media, media_matches, "subtitle")
    selected = {kind: track_choices.track_id(media_key, generation, kind, index)
                for kind, index in (("audio", audio_selected), ("subtitle", subtitle_selected))
                if type(index) is int and index >= 0}
    return track_choices.describe(media_key, generation, rows, selected=selected)


def resolve_choice(media, media_matches: bool, *, media_key: str, generation: str,
                   kind: str, requested: str, can_change: bool) -> tuple[int | None, str]:
    return track_choices.resolve(media_key, generation, _rows(media, media_matches, kind),
                                 kind, requested, can_change)
