"""Validation of one sender report: bounded fields, generic-title rejection, level measurements.

Pure functions, no state, no I/O; ``SenderMetadataBridge`` owns the lease and calls ``report``.
"""
from __future__ import annotations

import math
import re

MAX_SECONDS = 7 * 86400
_FIELDS = frozenset({"title", "duration", "position", "paused", "rate"})
_GENERIC = frozenset({"chrome", "chrome mirroring", "chrome tab casting",
                      "casting tab", "tab casting", "title unavailable"})


def _number(value, low, high):
    return (float(value) if type(value) in (int, float)
            and low <= value <= high and math.isfinite(value) else None)


def _levels(payload):
    """Validate four bounded source measurements; derive display flags here."""
    names = ("l", "r", "peak_l", "peak_r")
    if not isinstance(payload, dict) or set(payload) != set(names):
        return None
    values: dict[str, float] = {}
    for key in names:
        value = _number(payload[key], -60, 0)
        if value is None:
            return None
        values[key] = value
    if values["peak_l"] < values["l"] or values["peak_r"] < values["r"]:
        return None
    clip_l, clip_r = values["peak_l"] >= -1, values["peak_r"] >= -1
    return {**values, "floor": -60, "clip_l": clip_l, "clip_r": clip_r,
            "clip": clip_l or clip_r, "provenance": "sender_estimate"}


def report(payload):
    if (not isinstance(payload, dict) or not _FIELDS <= set(payload)
            or set(payload) - _FIELDS - {"levels"}):
        return None
    title = payload["title"]
    if title is not None:
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 200
                or title.strip().casefold() in _GENERIC
                or any(not ch.isprintable() or ch in "/\\@" for ch in title)
                or re.search(r":(?!\s)", title)
                or re.fullmatch(r"[0-9a-fA-F]{24,}", title.strip())):
            return None
        title = title.strip()
    duration = _number(payload["duration"], 0.001, MAX_SECONDS)
    position = _number(payload["position"], 0, MAX_SECONDS)
    rate = _number(payload["rate"], 0.05, 4)
    if (payload["duration"] is not None and duration is None
            or payload["position"] is not None and position is None
            or duration is not None and position is not None and position > duration
            or type(payload["paused"]) is not bool or rate is None
            or title is None and duration is None and position is None):
        return None
    result = dict(title=title, duration=duration, position=position,
                  paused=payload["paused"], rate=rate)
    raw_levels = payload.get("levels")
    if raw_levels is not None:
        levels = _levels(raw_levels)
        if levels is None:
            return None
        if not result["paused"]:
            result["levels"] = levels
    return result
