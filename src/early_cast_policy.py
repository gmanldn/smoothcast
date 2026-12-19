"""When may a still-arriving upload start casting? (#768)

Pure and GTK-free. Start once the projected time to finish the transfer, with a
safety margin, fits inside the media time already buffered plus the playback
that remains; otherwise keep waiting (the finished file is cast as before).
"""
from __future__ import annotations

from dataclasses import dataclass
import math

MIB = 1024 * 1024
FLOOR_BYTES = 16 * MIB     # start only with a real head buffered (~16 s at 8 Mbit/s)
CAP_BYTES = 64 * MIB       # relax the safety margin, not the sustainability requirement
SAFETY = 1.5               # transfer must finish 1.5x faster than playback needs
UNKNOWN_BITRATE_BPS = 8_000_000  # assume ~8 Mbit/s when duration is unknown
MIN_RATE_BPS = 1.0


@dataclass(frozen=True)
class Decision:
    start: bool
    reason: str  # "ok", "below_floor", "no_rate", "too_slow", "complete", "invalid"


def decide(received: int, size: int, rate_bps: float | None,
           bitrate_bps: float | None = None, *, floor: int = FLOOR_BYTES,
           cap: int = CAP_BYTES) -> Decision:
    """*rate_bps* is the smoothed acknowledged upload rate in bytes/s."""
    try:
        received, size = int(received), int(size)
    except (TypeError, ValueError, OverflowError):
        return Decision(False, "invalid")
    if size <= 0 or received < 0:
        return Decision(False, "invalid")
    if received >= size:
        return Decision(False, "complete")
    floor = max(0, min(int(floor), size // 2))
    if received < floor:
        return Decision(False, "below_floor")
    if rate_bps is None or not _positive_finite(rate_bps) or rate_bps < MIN_RATE_BPS:
        return Decision(False, "no_rate")
    bitrate = (bitrate_bps if bitrate_bps is not None and _positive_finite(bitrate_bps)
               else UNKNOWN_BITRATE_BPS)
    # At the soft cap reduce the safety margin, but never deliberately admit
    # a transfer projected to run out of buffered bytes before playback ends.
    margin = 1.0 if received >= max(floor, int(cap)) else SAFETY
    # Compare rates using the remaining fraction rather than dividing by a
    # potentially tiny bitrate or forming enormous absolute time estimates.
    required_rate = ((size - received) / size) * (bitrate / 8.0) * margin
    return Decision(rate_bps >= required_rate,
                    "ok" if rate_bps >= required_rate else "too_slow")


def _positive_finite(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return value > 0 and math.isfinite(value)
    except OverflowError:
        return False
