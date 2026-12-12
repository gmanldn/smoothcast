"""FFT broadband noise reduction stage (#6227). Pure: no I/O.

``afftdn`` was chosen from measurement: it adds a constant latency of about 1200 samples (25 ms at
48 kHz) and lowers a broadband floor; ``anlmdn`` reduced nothing on a broadband floor. The latency
is reported by ``latency_ms`` so lip-sync can be compensated; it is never hidden. Off emits nothing.
"""
from __future__ import annotations

import math

LATENCY_MS = 25.0
MAX_REDUCTION_DB = 24.0


def _num(value, low, high, default) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number)) if math.isfinite(number) else default


def filter_args(strength=0.0, floor_db=-45.0) -> list[str]:
    """``strength`` 0..1 maps to 0..24 dB of reduction; ``floor_db`` is the noise floor."""
    level = _num(strength, 0.0, 1.0, 0.0)
    if level < 0.05:
        return []
    return [f"afftdn=nr={level * MAX_REDUCTION_DB:.1f}:nf={_num(floor_db, -80.0, -20.0, -45.0):.0f}"]


def latency_ms(strength=0.0) -> float:
    """Latency this stage adds (0 when off)."""
    return LATENCY_MS if filter_args(strength) else 0.0
