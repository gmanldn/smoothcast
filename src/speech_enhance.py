"""Speech clean-up stages: de-esser and speech normaliser (#6227). Pure: no I/O.

Filter choice: FFmpeg ``deesser`` for sibilance (intensity ``i`` 0..1) and ``speechnorm`` for
raising quiet speech toward a target peak (``p``) with bounded gain (``e``). Both are native
FFmpeg filters, so there is no runtime dependency. Zero settings emit no filter, leaving the
default chain unchanged. Broadband noise reduction is not offered here: ``anlmdn`` and
``afftdn`` smear speech transients and add latency, so it needs its own measured design.
"""
from __future__ import annotations

import math


def _num(value, low, high, default) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number)) if math.isfinite(number) else default


def deesser_args(intensity=0.0) -> list[str]:
    """De-esser at ``intensity`` 0..1; 0 (or junk) emits nothing."""
    level = _num(intensity, 0.0, 1.0, 0.0)
    if level < 0.05:
        return []
    # Far over full scale ``deesser`` emits NaN and a following ``speechnorm`` never returns,
    # ignoring SIGTERM (#9558), so its input is held to full scale first (no added latency).
    return ["asoftclip=type=hard", f"deesser=i={level:.2f}:m=0.5:f=0.5"]


def speechnorm_args(peak=0.0, max_gain_db=12.0) -> list[str]:
    """Raise quiet speech toward ``peak`` (linear 0..0.95; 0 off) by at most ``max_gain_db``."""
    target = _num(peak, 0.0, 0.95, 0.0)
    if target < 0.1:
        return []
    expansion = 10 ** (_num(max_gain_db, 0.0, 24.0, 12.0) / 20.0)
    return [f"speechnorm=p={target:.2f}:e={min(50.0, max(1.0, expansion)):.2f}:c=1:r=0.0005:f=0.0001"]


def filter_args(deess=0.0, normalise_peak=0.0, max_gain_db=12.0) -> list[str]:
    """De-ess first, then normalise: raising level before de-essing would amplify sibilance."""
    return deesser_args(deess) + speechnorm_args(normalise_peak, max_gain_db)
