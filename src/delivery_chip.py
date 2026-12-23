"""Product-facing playback delivery chip (#5153). Pure, GTK-free, no I/O.

Turns already-observed delivery facts into one compact label plus optional
plain-language details. A *planned* mode is never reported as actual: until an
observation arrives the chip says Preparing. Missing facts read "Unknown"
and nothing private (paths, command lines) is ever copied through.
"""
from __future__ import annotations

import math
import re

_MODES = {"direct": ("Direct", "ok"), "remux": ("Remux", "info"),
          "transcode": ("Transcode", "info")}
_CODEC = re.compile(r"[A-Za-z0-9_.+-]{1,24}\Z")
MAX_NODE = 40
UNKNOWN = "Unknown"


def _num(value, *, low=0.0, high=1e6):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and low <= value <= high else None


def _stream(facts) -> str:
    if not isinstance(facts, dict):
        return UNKNOWN
    parts = []
    codec = facts.get("video_codec")
    if isinstance(codec, str) and _CODEC.fullmatch(codec):
        parts.append(codec.upper())
    height = _num(facts.get("height"), low=1, high=8640)
    if height:
        parts.append(f"{round(height)}p")
    fps = _num(facts.get("fps"), low=1, high=1000)
    if fps:
        parts.append(f"{round(fps)} fps")
    if isinstance(facts.get("hdr"), bool):
        parts.append("HDR" if facts["hdr"] else "SDR")
    return " ".join(parts) or UNKNOWN


def _range(facts) -> str:
    if isinstance(facts, dict) and isinstance(facts.get("hdr"), bool):
        return "HDR" if facts["hdr"] else "SDR"
    return UNKNOWN


def _clean_text(value, limit) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(re.sub(r"[<>\x00-\x1f]", " ", value).split())
    return text[:limit]


def describe(state, current_generation=None) -> dict:
    """Chip for *state*; observations from another generation are ignored."""
    state = state if isinstance(state, dict) else {}
    generation = state.get("generation")
    stale = (current_generation is not None and generation is not None
             and generation != current_generation)
    actual = None if stale else state.get("actual_mode")
    if actual in _MODES:
        label, tone = _MODES[actual]
    elif not stale and state.get("planned_mode") in _MODES:
        label, tone = "Preparing", "pending"
    else:
        label, tone = UNKNOWN, "unknown"
    observed = {} if stale or actual not in _MODES else state
    reason = _clean_text(observed.get("reason"), 120) if actual in ("remux", "transcode") else ""
    buffer_s = _num(observed.get("buffer_s"), high=86400)
    rate = _num(observed.get("throughput_mbps"), high=100000)
    node = _clean_text(observed.get("node"), MAX_NODE)
    details = [
        ("Source", _stream(observed.get("source"))),
        ("Delivered video", _stream(observed.get("delivered"))),
        ("Dynamic range", _range(observed.get("delivered"))),
        ("Buffer", f"{buffer_s:.0f} s" if buffer_s is not None else UNKNOWN),
        ("Throughput", f"{rate:.1f} Mbit/s" if rate is not None else UNKNOWN),
    ]
    if node:
        details.append(("Served by", node))
    delivered = dict(details)["Delivered video"]
    aria = f"Playback delivery: {label}" + (f", {delivered}" if delivered != UNKNOWN else "")
    return {"label": label, "tone": tone, "reason": reason,
            "details": tuple(details), "aria": aria}
