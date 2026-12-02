"""When may a still-arriving upload start casting? (#768)

Pure and GTK-free. Start once the projected time to finish the transfer, with a
safety margin, fits inside the media time already buffered plus the playback
that remains; otherwise keep waiting (the finished file is cast as before).
"""
from __future__ import annotations

from dataclasses import dataclass

MIB = 1024 * 1024
FLOOR_BYTES = 16 * MIB     # start only with a real head buffered (~16 s at 8 Mbit/s)
CAP_BYTES = 64 * MIB       # never wait longer than this for a slow link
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
    except (TypeError, ValueError):
        return Decision(False, "invalid")
    if size <= 0 or received < 0:
        return Decision(False, "invalid")
    if received >= size:
        return Decision(False, "complete")
    floor = max(0, min(int(floor), size // 2))
    if received < floor:
        return Decision(False, "below_floor")
    if received >= max(floor, int(cap)):
        return Decision(True, "ok")  # bounded wait: the reader blocks if bytes run short
    if not isinstance(rate_bps, (int, float)) or not rate_bps >= MIN_RATE_BPS:
        return Decision(False, "no_rate")
    bitrate = bitrate_bps if isinstance(bitrate_bps, (int, float)) and bitrate_bps > 0 \
        else UNKNOWN_BITRATE_BPS
    playback_bps = bitrate / 8.0  # bytes of media consumed per second of playback
    transfer_s = (size - received) / float(rate_bps)
    # Playback can run for (received / playback_bps) seconds before it needs more.
    runway_s = received / playback_bps
    return (Decision(True, "ok") if transfer_s * SAFETY <= runway_s + (size - received) / playback_bps
            else Decision(False, "too_slow"))
