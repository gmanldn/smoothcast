"""First paint of a new cast (#4000 owner rulings 1, 3 and 4).

1. Our own stream shows the title, length and artwork we already know the
   moment the cast is accepted; the receiver confirms afterwards.
3. A local file's length, read by the browser from the media header at pick
   time, travels with the upload as a provisional length; the host's ffprobe
   (crawl or LOAD) confirms it and always wins.
4. Title precedence: ours wins for our own streams, the receiver's for external
   casts, and a generic receiver or app name never replaces a real title.

Pure helpers plus two small bounded maps; the only I/O is one stat for artwork.
"""
from __future__ import annotations

import math
from pathlib import Path

# Longer than any real film or album; a larger "length" is a broken header.
MAX_PROVISIONAL_SECONDS = 7 * 24 * 3600.0
_MAX_REMEMBERED = 64

# Names receivers and Cast apps report when they have no media title of their own.
GENERIC_TITLES = frozenset({
    "default media receiver", "styled media receiver", "media receiver", "backdrop",
    "chromecast", "google cast", "ready to cast", "casting", "smoothcast",
    "external stream", "now playing", "unknown", "untitled",
})


def provisional_seconds(value: object) -> float | None:
    """The browser's media-header length, or None when it is not a plausible length."""
    if type(value) not in (int, float) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    seconds = float(value)
    return round(seconds, 3) if 0 < seconds <= MAX_PROVISIONAL_SECONDS else None


def _bounded_put(store: dict, key: str, value: float) -> None:
    store.pop(key, None)
    store[key] = value
    while len(store) > _MAX_REMEMBERED:
        store.pop(next(iter(store)))


def remember_upload(server, upload_id: object, value: object) -> None:
    """Keep a valid provisional length for an upload until it is cast or queued."""
    seconds = provisional_seconds(value)
    if seconds is None or not isinstance(upload_id, str) or not upload_id:
        return
    store = getattr(server, "provisional_durations", None)
    if not isinstance(store, dict):
        store = server.provisional_durations = {}
    _bounded_put(store, upload_id, seconds)


def upload_seconds(server, upload_id: object) -> float | None:
    """The provisional length recorded for ``upload_id`` (early cast and completion both read it)."""
    store = getattr(server, "provisional_durations", None)
    return store.get(upload_id) if isinstance(store, dict) and isinstance(upload_id, str) else None


def note(host, path: object, value: object) -> None:
    """Record a provisional length for a cast or queued path; invalid hints are dropped."""
    seconds = provisional_seconds(value)
    if seconds is None:
        return
    store = getattr(host, "_portal_provisional_durations", None)
    if not isinstance(store, dict):
        store = host._portal_provisional_durations = {}
    _bounded_put(store, str(path), seconds)


def known_duration(host, path: object) -> tuple[float, bool]:
    """``(seconds, provisional)`` for ``path`` before the receiver reports it.

    The host's own probe (desktop queue durations, then the Up Next crawl) wins;
    the browser's provisional length is the last resort. ``(0.0, False)`` when unknown.
    """
    key = str(path)
    probed = (getattr(host, "queue_durations", None) or {}).get(key) or 0.0
    if not probed:
        crawler = getattr(host, "_queue_crawler", None)
        status = crawler.status(key) if crawler is not None else None
        probed = (status or {}).get("duration") or 0.0
    if type(probed) in (int, float) and math.isfinite(probed) and probed > 0:
        return float(probed), False
    seconds = (getattr(host, "_portal_provisional_durations", None) or {}).get(key)
    return (seconds, True) if seconds else (0.0, False)


def is_generic(title: object, *names: object) -> bool:
    """True for an empty title or one that only names a receiver or app."""
    text = title.strip().casefold() if isinstance(title, str) else ""
    if not text:
        return True
    return text in GENERIC_TITLES or any(
        isinstance(name, str) and name.strip() and text == name.strip().casefold() for name in names)


def choose_title(ours: object, reported: object, *, own: bool, names: tuple = ()) -> str:
    """Ours wins for our own streams; the receiver's wins for external casts.

    A generic receiver or app name (``names`` adds the receiver's own labels)
    never wins over a real title from either side.
    """
    ours_text = ours.strip() if isinstance(ours, str) and not is_generic(ours, *names) else ""
    theirs = reported.strip() if isinstance(reported, str) and not is_generic(reported, *names) else ""
    return (ours_text or theirs) if own else (theirs or ours_text)


def starting_cover_path(item: object) -> Path | None:
    """The file whose artwork can be looked up while a LOAD prepares, or None.

    A growing ``.partial`` upload is never decoded for artwork.
    """
    if not isinstance(item, str) or not item:
        return None
    path = Path(item)
    if not path.is_absolute() or path.suffix.lower() == ".partial":
        return None
    try:
        return path if path.is_file() and not path.is_symlink() else None
    except OSError:
        return None
