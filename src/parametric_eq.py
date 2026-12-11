"""Parametric channel equaliser model and FFmpeg filter builder (#6224). Pure: no I/O.

A curve is a list of 1..MAX_BANDS bands, each ``{type, freq, gain, q, on}``. Everything is
validated and clamped so a bad value can never yield an invalid filter graph. A flat or
bypassed curve emits no filter, leaving the default audio chain byte-identical. A negative
preamp offsets the largest boost for headroom. The legacy 10-band graphic EQ
(``equalizer.py``) is untouched and can later map onto a preset here.
"""
from __future__ import annotations

import math

TYPES = ("peak", "lowshelf", "highshelf", "highpass", "lowpass")
MIN_BANDS, MAX_BANDS = 6, 10
FREQ_MIN, FREQ_MAX = 20.0, 20000.0
GAIN_MAX_DB = 15.0
Q_MIN, Q_MAX = 0.1, 10.0
_GAINED = ("peak", "lowshelf", "highshelf")


def band(kind="peak", freq=1000.0, gain=0.0, q=1.0, on=True) -> dict:
    return {"type": kind, "freq": freq, "gain": gain, "q": q, "on": on}


# Default layout: HP, low shelf, three bells, high shelf, LP. Flat until gains are set.
_LAYOUT = (("highpass", 20), ("lowshelf", 100), ("peak", 400), ("peak", 1500),
           ("peak", 4000), ("highshelf", 10000), ("lowpass", 20000))


def flat() -> list[dict]:
    return [band(k, f, 0.0, 0.707 if k not in ("peak",) else 1.0, k in _GAINED) for k, f in _LAYOUT]


PRESETS: dict[str, tuple[str, list[dict]]] = {
    "flat": ("Flat", flat()),
    "speech": ("Speech", [band("highpass", 80, 0, 0.707), band("lowshelf", 120, -2, 0.707),
                          band("peak", 300, -2, 1.0), band("peak", 2500, 3, 1.2),
                          band("peak", 4500, 2, 1.0), band("highshelf", 9000, -2, 0.707)]),
    "warm_vocal": ("Warm vocal", [band("highpass", 70, 0, 0.707), band("lowshelf", 150, 2, 0.707),
                                  band("peak", 250, 1.5, 1.0), band("peak", 3000, -1.5, 1.2),
                                  band("peak", 6000, -1, 1.0), band("highshelf", 10000, 1.5, 0.707)]),
}
DEFAULT = "flat"


def _num(value, low, high, default) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number)) if math.isfinite(number) else default


def clamp_band(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    kind = raw.get("type") if raw.get("type") in TYPES else "peak"
    return {"type": kind,
            "freq": _num(raw.get("freq"), FREQ_MIN, FREQ_MAX, 1000.0),
            "gain": _num(raw.get("gain"), -GAIN_MAX_DB, GAIN_MAX_DB, 0.0) if kind in _GAINED else 0.0,
            "q": _num(raw.get("q"), Q_MIN, Q_MAX, 0.707 if kind != "peak" else 1.0),
            "on": raw.get("on", True) is not False}


def clamp(bands) -> list[dict]:
    """1..MAX_BANDS valid bands; a malformed or too-short curve falls back to flat."""
    if not isinstance(bands, (list, tuple)) or not (MIN_BANDS <= len(bands) <= MAX_BANDS):
        return [dict(b) for b in PRESETS[DEFAULT][1]]
    return [clamp_band(b) for b in bands]


def normalize(name) -> str:
    return name if isinstance(name, str) and name in PRESETS else DEFAULT


def bands_for(name, custom=None) -> list[dict]:
    return clamp(custom) if name == "custom" else clamp(PRESETS[normalize(name)][1])


def _active(b) -> bool:
    if not b["on"]:
        return False
    if b["type"] in _GAINED:
        return abs(b["gain"]) >= 0.05
    return True


def filter_args(name=DEFAULT, custom=None, bypass=False) -> list[str]:
    """FFmpeg ``-af`` fragments; empty when bypassed or when nothing alters the signal."""
    if bypass:
        return []
    bands = [b for b in bands_for(name, custom) if _active(b)]
    # An untouched edge filter (HP at 20 Hz, LP at 20 kHz) is inaudible; do not emit it.
    bands = [b for b in bands if not (b["type"] == "highpass" and b["freq"] <= FREQ_MIN)
             and not (b["type"] == "lowpass" and b["freq"] >= FREQ_MAX)]
    if not bands:
        return []
    boost = max([0.0] + [b["gain"] for b in bands if b["type"] in _GAINED])
    chain = [f"volume={-boost:.1f}dB"] if boost >= 0.05 else []
    for b in bands:
        f, q = f"{b['freq']:.1f}", f"{b['q']:.3f}"
        if b["type"] == "peak":
            chain.append(f"equalizer=f={f}:t=q:w={q}:g={b['gain']:.1f}")
        elif b["type"] in ("lowshelf", "highshelf"):
            chain.append(f"{b['type']}=f={f}:t=q:w={q}:g={b['gain']:.1f}")
        else:
            chain.append(f"{b['type']}=f={f}:t=q:w={q}")
    return chain
