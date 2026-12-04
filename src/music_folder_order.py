"""GUI-free proposed order for a browser-picked music folder (#3063).

The desktop "Review music order" step ordered tracks with
``music_import.order_tracks`` and labelled rows in ``music_import_ui``. Both now
live here so the web page and the native dialog share one rule. A browser only
knows relative names (``webkitRelativePath``), never host paths or tags, so the
web order is the same filename fallback the desktop uses for untagged albums:
albums stay in the order their first file appeared, tracks follow natural order.
"""
from __future__ import annotations

from pathlib import PurePath, PurePosixPath

import music_import
import streamer

MAX_ENTRIES = 5000
MAX_NAME = 400


def track_label(path: str, media: object = None) -> str:
    """``Artist - Title . Album`` from tags when present, else the file name."""
    title = f"{media.artist} — " if media is not None and getattr(media, "artist", "") else ""
    title += media.title if media is not None and getattr(media, "title", "") else PurePath(path).name
    if media is not None and getattr(media, "album", ""):
        title += f" · {media.album}"
    return title


def _clean(raw: object) -> str:
    if not isinstance(raw, str) or len(raw) > MAX_NAME:
        return ""
    text = raw.replace("\\", "/")
    if any(not ch.isprintable() for ch in text):
        return ""
    parts = [part for part in text.split("/") if part not in ("", ".", "..")]
    return "/".join(parts)


def review(names: object) -> dict:
    """Return ``{"tracks": [{"index", "label", "folder"}], "skipped", "truncated"}``.

    ``index`` points back into *names* so the page reorders its own File objects.
    Non-audio, unsafe, over-long and duplicate names are skipped, never echoed.
    """
    if not isinstance(names, list):
        return {"tracks": [], "skipped": 0, "truncated": False}
    truncated = len(names) > MAX_ENTRIES
    seen: dict[str, int] = {}
    skipped = 0
    for index, raw in enumerate(names[:MAX_ENTRIES]):
        clean = _clean(raw)
        if (not clean or PurePosixPath(clean).suffix.casefold() not in streamer.AUDIO_EXTS
                or clean in seen):
            skipped += 1
            continue
        seen[clean] = index
    ordered = music_import.order_tracks(list(seen), {})
    return {
        "tracks": [{"index": seen[path], "label": track_label(path),
                    "folder": PurePosixPath(path).parent.name} for path in ordered],
        "skipped": skipped, "truncated": truncated,
    }
