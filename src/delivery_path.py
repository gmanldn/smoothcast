"""Product-facing delivery path summary (#5153).

Pure: turns an *observed* delivery record into one chip plus optional details.
Planned state never stands in for actual state, missing or invalid metrics are
shown as ``Unknown``, and free-form reasons or unauthorised node names are
never echoed (no private engineering information).
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Optional

UNKNOWN = "Unknown"
_CHIPS = {"direct": "Direct", "remux": "Remux",
          "transcode": "Transcode", "preparing": "Preparing"}
_REASONS = {
    "video_codec_unsupported": "The video format is not supported by this device.",
    "audio_codec_unsupported": "The audio format is not supported by this device.",
    "container_unsupported": "The file type is not supported by this device.",
    "bitrate_too_high": "The video is too demanding for this connection or device.",
    "hdr_to_sdr": "This device cannot show HDR, so the picture is converted to SDR.",
}
_GENERIC_REASON = "The file is being converted to play on this device."


@dataclass(frozen=True)
class DeliverySummary:
    chip: str
    reason: str
    details: tuple


def _num(value: Any, *, positive: bool = False) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        return None
    return float(value)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else UNKNOWN


def summarize_delivery(observed: Optional[Mapping[str, Any]],
                       planned: Optional[str] = None) -> DeliverySummary:
    """``planned`` is accepted for callers' convenience but never used."""
    obs = observed if isinstance(observed, Mapping) else {}
    mode = obs.get("mode")
    chip = _CHIPS.get(mode, UNKNOWN) if isinstance(mode, str) else UNKNOWN
    reason = ""
    if mode in ("remux", "transcode"):
        code = obs.get("reason")
        reason = _REASONS.get(code, _GENERIC_REASON) if isinstance(code, str) \
            else _GENERIC_REASON

    w, h = _num(obs.get("width"), positive=True), _num(obs.get("height"), positive=True)
    fps, buf = _num(obs.get("fps"), positive=True), _num(obs.get("buffer_s"))
    tput = _num(obs.get("throughput_mbps"))
    hdr = obs.get("hdr")
    details = [
        ("Source codec", _text(obs.get("source_codec"))),
        ("Delivered codec", _text(obs.get("delivered_codec"))),
        ("Resolution", f"{int(w)}x{int(h)}" if w and h else UNKNOWN),
        ("Frame rate", f"{fps:.0f} fps" if fps else UNKNOWN),
        ("Dynamic range", ("HDR" if hdr else "SDR") if isinstance(hdr, bool) else UNKNOWN),
        ("Buffer", f"{buf:.1f} s" if buf is not None else UNKNOWN),
        ("Throughput", f"{tput:.1f} Mbit/s" if tput is not None else UNKNOWN),
    ]
    if obs.get("node_authorised") is True and _text(obs.get("node")) != UNKNOWN:
        details.append(("Node", _text(obs.get("node"))))
    return DeliverySummary(chip, reason, tuple(details))
