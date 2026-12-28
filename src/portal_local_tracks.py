"""Bounded local playback choices from sanitized probe facts (#5030).

Pure policy: which soundtracks this device may offer and the trusted route for
one chosen track. No file access, subprocess, HTTP or receiver control, and
never a client-supplied stream index, MIME or route. Callers must bind the
evidence to a verified source generation before offering or serving anything.
"""
from __future__ import annotations

import portal_local_route

MAX_ROWS = 32
MAX_INDEX = 65535
MAX_LABEL = 96


def _streams(facts):
    facts = facts if isinstance(facts, dict) else {}
    rows = facts.get("streams")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        return []
    return [row for row in rows if isinstance(row, dict)]


def _index(row):
    value = row.get("index")
    return value if type(value) is int and 0 <= value <= MAX_INDEX else None


def _tag(row, key):
    """A bounded, print-safe tag. Paths and URLs from a file are never echoed."""
    tags = row.get("tags")
    value = tags.get(key) if isinstance(tags, dict) else None
    if not isinstance(value, str) or len(value) > 200:
        return ""
    value = value.strip()[:40]
    if any(c in "/\\@" or not c.isprintable() for c in value) or "://" in value:
        return ""
    return value


def _label(row):
    """Label from the source's own bounded tags; never a guessed language."""
    named = _tag(row, "title") or _tag(row, "language")
    codec = row.get("codec_name")
    codec = codec.upper() if isinstance(codec, str) and codec else ""
    channels = row.get("channels")
    detail = (codec + (f" {channels}ch" if type(channels) is int and channels > 0 else "")).strip()
    label = f"{named} · {detail}" if named and detail else (named or detail)
    return label[:MAX_LABEL] or "Audio track"


def _video_index(facts):
    """The one video stream a bounded local rendition would keep, or None.

    Mirrors the stream selection the shared route policy uses, without coupling
    the choice to whether an audio track is also selectable (#5030).
    """
    videos = [row for row in _streams(facts)
              if row.get("codec_type") == "video"
              and not (row.get("disposition") or {}).get("attached_pic")]
    if len(videos) == 1:
        return _index(videos[0])
    defaults = [row for row in videos if (row.get("disposition") or {}).get("default") == 1]
    return _index(defaults[0]) if len(defaults) == 1 else None


def audio_rows(facts):
    """Bounded, index-ordered audio tracks a local player may offer."""
    rows = []
    for row in _streams(facts):
        if row.get("codec_type") != "audio":
            continue
        index = _index(row)
        if index is None:
            continue
        disposition = row.get("disposition")
        disposition = disposition if isinstance(disposition, dict) else {}
        codec = row.get("codec_name")
        rows.append({"index": index, "label": _label(row),
                     "codec": codec if isinstance(codec, str) else "",
                     "channels": row.get("channels") if type(row.get("channels")) is int else None,
                     "default": disposition.get("default") == 1})
    rows.sort(key=lambda row: row["index"])
    return rows[:MAX_ROWS]


def audio_menu(facts, kind, *, video_index=None):
    """``audio_rows`` plus whether each track can actually play here (#5030).

    An unavailable track stays visible with its honest reason so a picker is
    never silently missing a soundtrack the file really has.
    """
    rows = []
    for row in audio_rows(facts):
        route, reason = audio_choice(facts, kind, row["index"], video_index=video_index)
        rows.append({**row, "available": route is not None, "reason": reason})
    seen, counts = {}, {}
    for row in rows:
        counts[row["label"]] = counts.get(row["label"], 0) + 1
    for row in rows:  # identical labels are numbered so the listener can tell them apart
        label = row["label"]
        if counts[label] > 1:
            seen[label] = seen.get(label, 0) + 1
            suffix = f" #{seen[label]}"
            row["label"] = label[:MAX_LABEL - len(suffix)] + suffix
    return rows


def select_audio(facts, requested):
    """``(index, "")`` for this exact track, else ``(None, honest reason)``."""
    if type(requested) is not int or not 0 <= requested <= MAX_INDEX:
        return None, "That soundtrack is not available for local playback."
    if not any(row["index"] == requested for row in audio_rows(facts)):
        return None, "That soundtrack is not in this media."
    return requested, ""


def audio_choice(facts, kind, requested, *, video_index=None):
    """``(Route, "")`` for the chosen track, else ``(None, honest refusal)``.

    A lossless copy is preferred; otherwise the same chosen streams are offered
    through the bounded local transcode. Refusal is explicit, never a silent
    switch to a different soundtrack.
    """
    index, reason = select_audio(facts, requested)
    if index is None:
        return None, reason
    if kind == "video":
        video = video_index if video_index is not None else _video_index(facts)
        if video is None:
            return None, "That soundtrack cannot play on this device."
    else:
        video = None
    mime = portal_local_route.profile_mime(facts, kind, video_index=video,
                                           audio_index=index)
    route = portal_local_route.choose(facts, kind, supported=(() if mime is None else (mime,)),
                                      video_index=video, audio_index=index,
                                      transcode_available=True)
    if route.mode not in {"remux", "transcode"}:
        return None, "That soundtrack cannot play on this device."
    try:
        if route.mode == "remux":
            portal_local_route.copy_args(route, kind)
        else:
            portal_local_route.select_args(route, kind)
    except ValueError:
        return None, "That soundtrack cannot play on this device."
    return route, ""
