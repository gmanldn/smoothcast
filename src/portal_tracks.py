"""Bounded selectable audio/embedded-subtitle metadata for the portal state (#635).

Extracted from ``cast_portal`` so its state builder stays within budget. Pure:
reads only the current media's cached streams.
"""
from __future__ import annotations

from itertools import islice


def audio_tracks(media, media_matches: bool) -> list[dict]:
    tracks: list[dict] = []
    if media_matches:
        for track in islice(getattr(media, "audio_streams", ()), 32):
            index = getattr(track, "index", None)
            if type(index) is int and 0 <= index <= 4096:
                label = getattr(track, "label", "")
                label = label.strip()[:120] if isinstance(label, str) else ""
                tracks.append({"index": index, "label": label or f"Audio track {index + 1}"})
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
                tracks.append({"index": index, "label": label or f"Subtitle track {index + 1}"})
    return tracks
