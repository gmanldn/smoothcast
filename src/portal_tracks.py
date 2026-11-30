"""Bounded selectable audio/embedded-subtitle metadata for the portal state (#635).

Extracted from ``cast_portal`` so its state builder stays within budget. Pure:
reads only the current media's cached streams.
"""
from __future__ import annotations

from itertools import islice

import track_choices


def audio_tracks(media, media_matches: bool) -> list[dict]:
    tracks: list[dict] = []
    if media_matches:
        for track in islice(getattr(media, "audio_streams", ()), 32):
            index = getattr(track, "index", None)
            if type(index) is int and 0 <= index <= 4096:
                label = getattr(track, "label", "")
                label = label.strip()[:120] if isinstance(label, str) else ""
                tracks.append({"index": index, "label": label or f"Audio track {index + 1}",
                               "codec": getattr(track, "codec", "")})
    return tracks


def subtitle_tracks(media, media_matches: bool) -> list[dict]:
    tracks: list[dict] = []
    if media_matches:
        for track in islice(getattr(media, "subtitle_tracks", ()), 32):
            index = getattr(track, "index", None)
            if (type(index) is int and 0 <= index <= 4096
                    and getattr(track, "is_supported", False)):
                label = getattr(track, "label", "")
                label = label.strip()[:120] if isinstance(label, str) else ""
                tracks.append({"index": index, "label": label or f"Subtitle track {index + 1}",
                               "codec": getattr(track, "codec", ""),
                               "forced": bool(getattr(track, "forced", False))})
    return tracks


def choices(media, media_matches: bool, *, media_key: str, generation: str,
            audio_selected: int = -1, subtitle_selected: int = -1) -> dict:
    """Publish opaque, current-session choices instead of stream indexes."""
    rows = []
    for kind, values in (("audio", audio_tracks(media, media_matches)),
                         ("subtitle", subtitle_tracks(media, media_matches))):
        for value in values:
            rows.append({"kind": kind, "index": value["index"],
                         "language": value["label"], "codec": value.get("codec", ""),
                         "forced": value.get("forced", False)})
    selected_ids = {}
    for kind, index in (("audio", audio_selected), ("subtitle", subtitle_selected)):
        if type(index) is int and index >= 0:
            selected_ids[kind] = track_choices.track_id(media_key, generation, kind, index)
    return track_choices.describe(media_key, generation, rows, selected=selected_ids)


def resolve_choice(media, media_matches: bool, *, media_key: str, generation: str,
                   kind: str, requested: str, can_change: bool) -> tuple[int | None, str]:
    values = (audio_tracks(media, media_matches) if kind == "audio"
              else subtitle_tracks(media, media_matches) if kind == "subtitle" else [])
    rows = [{"kind": kind, "index": row["index"], "language": row["label"],
             "codec": row.get("codec", ""), "forced": row.get("forced", False)}
            for row in values]
    return track_choices.resolve(media_key, generation, rows, kind, requested, can_change)
