"""Bounded reusable technical facts from a probe already paid for.

Only selected fields survive; never retain ffprobe's filename, URL, arbitrary
tags, attachments or extradata. No file access and no additional subprocess.
"""
from __future__ import annotations

import math
import re
from fractions import Fraction

MAX_TRACKS = 128
MAX_NUMBER = 2**53 - 1
MAX_TEXT = 160

_FORMAT_NUMBERS = {"size": MAX_NUMBER, "bit_rate": 10**10}
_TRACK_NUMBERS = {"index": 65535, "width": 32768, "height": 32768, "channels": 256,
                  "sample_rate": 10**6, "bit_rate": 10**10, "level": 999,
                  "bits_per_raw_sample": 128}
_TRACK_TOKENS = ("codec_type", "codec_name", "profile", "pix_fmt", "color_space",
                 "color_transfer", "color_primaries", "color_range", "field_order",
                 "channel_layout", "sample_fmt")
_TAGS = ("title", "artist", "album", "album_artist", "date", "genre",
         "show", "season_number", "episode_sort", "track", "disc")


def _number(value, maximum):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        if not re.fullmatch(r"[0-9]{1,16}", value):
            return None
        value = int(value)
    return value if type(value) is int and 0 <= value <= maximum else None


def _text(value):
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        return None
    # Avoid storing paths, URLs and control characters from untrusted tags.
    if any(c in "/\\@" or not c.isprintable() for c in value) or "://" in value:
        return None
    return value.strip() or None


def _token(value):
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._,()+:-]{0,79}", value):
        return value
    return None


def _fps(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if isinstance(value, str) and (len(value) > 32 or not re.fullmatch(r"[0-9]+(?:[./][0-9]+)?", value)):
        return None
    try:
        number = float(Fraction(value))
    except (ValueError, OverflowError, ZeroDivisionError):
        return None
    return number if math.isfinite(number) and 0 < number <= 1000 else None


def _numbers(row, limits):
    return {key: n for key, cap in limits.items() if (n := _number(row.get(key), cap)) is not None}


def _tags(raw, allowed):
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key, value in raw.items():
        if isinstance(key, str) and key.casefold() in allowed:
            value = _text(value)
            if value is not None:
                result[key.casefold()] = value
    return result


def extract(data):
    """Compact JSON-safe evidence. Unknown fields are absent, not invented."""
    if not isinstance(data, dict):
        return {}
    fmt = data.get("format")
    fmt = fmt if isinstance(fmt, dict) else {}
    result = _numbers(fmt, _FORMAT_NUMBERS)
    name = _token(fmt.get("format_name"))
    if name:
        result["format_name"] = name
    tags = _tags(fmt.get("tags"), _TAGS)
    if tags:
        result["tags"] = tags
    streams = data.get("streams")
    tracks = []
    for row in streams[:MAX_TRACKS] if isinstance(streams, list) else ():
        if not isinstance(row, dict) or row.get("codec_type") not in ("video", "audio", "subtitle"):
            continue
        track = _numbers(row, _TRACK_NUMBERS)
        track.update({key: token for key in _TRACK_TOKENS if (token := _token(row.get(key)))})
        fps = _fps(row.get("avg_frame_rate"))
        if fps is not None:
            track["avg_frame_rate"] = fps
        stream_tags = _tags(row.get("tags"), ("language", "title"))
        if stream_tags:
            track["tags"] = stream_tags
        disposition = row.get("disposition")
        if isinstance(disposition, dict):
            flags = {key: int(disposition[key]) for key in ("default", "forced", "attached_pic")
                     if type(disposition.get(key)) in (int, bool) and disposition[key] in (0, 1)}
            if flags:
                track["disposition"] = flags
        tracks.append(track)
    if tracks:
        result["streams"] = tracks
    return result


def _merge_fields(preferred, supplementary):
    """Fill missing allowlisted fields; a weaker observation cannot replace a value."""
    result = {**supplementary, **preferred}
    for name in ("tags", "disposition"):
        if name in preferred and name in supplementary:
            result[name] = {**supplementary[name], **preferred[name]}
    return result


def _indexed(rows):
    indexed = {}
    for row in rows:
        index = row.get("index")
        if type(index) is not int or index in indexed:
            return None
        indexed[index] = row
    return indexed


def merge(preferred, supplementary):
    """Accumulate measured facts for one content key, never infer track identity.

    Inputs are revalidated. A finite probe's positive values outrank sidecar
    evidence; only unique absolute stream indices with compatible types and
    codecs can be joined. No positional matching or fabricated values.
    """
    primary = extract({"format": preferred, "streams": preferred.get("streams")})
    secondary = extract({"format": supplementary, "streams": supplementary.get("streams")})
    result = _merge_fields(primary, secondary)
    first, second = primary.get("streams", []), secondary.get("streams", [])
    if first and second:
        left, right = _indexed(first), _indexed(second)
        result["streams"] = first
        if left is not None and right is not None:
            tracks = []
            for index, row in left.items():
                other = right.get(index)
                if (other is not None and row["codec_type"] == other["codec_type"]
                        and (not row.get("codec_name") or not other.get("codec_name")
                             or row["codec_name"] == other["codec_name"])):
                    row = _merge_fields(row, other)
                tracks.append(row)
            tracks.extend(row for index, row in right.items() if index not in left)
            result["streams"] = tracks[:MAX_TRACKS]
    return result
