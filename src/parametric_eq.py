"""Parametric channel equaliser model and FFmpeg filter builder (#6224). Pure: no I/O.

A curve is a list of 1..MAX_BANDS bands, each ``{type, freq, gain, q, on}``. Everything is
validated and clamped so a bad value can never yield an invalid filter graph. A flat or
bypassed curve emits no filter, leaving the default audio chain byte-identical. A negative
preamp offsets the largest boost for headroom. The legacy 10-band graphic EQ
(``equalizer.py``) is untouched and can later map onto a preset here.
"""
from __future__ import annotations

import math

import dialogue_compressor

TYPES = ("peak", "lowshelf", "highshelf", "highpass", "lowpass")
MIN_BANDS, MAX_BANDS = 6, 10
FREQ_MIN, FREQ_MAX = 20.0, 20000.0
GAIN_MAX_DB = 15.0
# Boost that reaches the output untouched by the preamp; a limiter catches the overs.
DRIVE_DB = 12.0
LIMITER = dialogue_compressor.LIMITER
Q_MIN, Q_MAX = 0.1, 10.0
# 16-bit input keeps ffmpeg's biquads in s16p, where a boost hard-clips before the limiter.
HEADROOM_FORMAT = "aformat=sample_fmts=dbl"
_GAINED = ("peak", "lowshelf", "highshelf")
_OFF = (False, None, "false", "off", "no")  # stored encodings of a disabled band; 0 == False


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
CUSTOM = "custom"
PRESETS.update({
    "bass_boost": ("Bass boost", [band("highpass", 30, 0, 0.707), band("lowshelf", 110, 4, 0.707),
                                  band("peak", 250, 1, 1.0), band("peak", 1500, 0, 1.0),
                                  band("peak", 4000, 0, 1.0), band("highshelf", 10000, 0, 0.707)]),
    "bright": ("Bright", [band("highpass", 30, 0, 0.707), band("lowshelf", 120, 0, 0.707),
                          band("peak", 400, -1, 1.0), band("peak", 3000, 2, 1.0),
                          band("peak", 6000, 2, 1.0), band("highshelf", 9000, 3, 0.707)]),
    "night": ("Night", [band("highpass", 100, 0, 0.707), band("lowshelf", 120, -4, 0.707),
                        band("peak", 400, 0, 1.0), band("peak", 2000, 1, 1.0),
                        band("peak", 4000, 0, 1.0), band("highshelf", 8000, -3, 0.707)]),
})
PRESETS.update({
    "cinema": ("Cinema", [band("highpass", 65, 0, 0.707), band("lowshelf", 120, -2, 0.707),
                       band("peak", 350, -2), band("peak", 1000, 1),
                       band("peak", 3000, 3), band("highshelf", 9000, 1, 0.707)]),
    "acoustic": ("Acoustic", [band("highpass", 35, 0, 0.707), band("lowshelf", 120, -1, 0.707),
                       band("peak", 350, 1), band("peak", 1000, 1.5),
                       band("peak", 3000, 2), band("highshelf", 9000, 1, 0.707)]),
    "rock": ("Rock", [band("highpass", 30, 0, 0.707), band("lowshelf", 120, 3, 0.707),
                       band("peak", 350, 1), band("peak", 1000, -1),
                       band("peak", 3000, 2), band("highshelf", 9000, 2, 0.707)]),
    "electronic": ("Electronic", [band("highpass", 30, 0, 0.707), band("lowshelf", 120, 4, 0.707),
                       band("peak", 350, 0), band("peak", 1000, -2),
                       band("peak", 3000, 0), band("highshelf", 9000, 3, 0.707)]),
    "classical": ("Classical", [band("highpass", 25, 0, 0.707), band("lowshelf", 120, 0, 0.707),
                       band("peak", 350, -1), band("peak", 1000, 0),
                       band("peak", 3000, 1), band("highshelf", 9000, 1, 0.707)]),
    "jazz": ("Jazz", [band("highpass", 30, 0, 0.707), band("lowshelf", 120, 2, 0.707),
                       band("peak", 350, 1), band("peak", 1000, -1),
                       band("peak", 3000, 1), band("highshelf", 9000, 1, 0.707)]),
    "small_speakers": ("Small speakers", [band("highpass", 100, 0, 0.707), band("lowshelf", 120, -4, 0.707),
                       band("peak", 350, -1), band("peak", 1000, 0),
                       band("peak", 3000, 2), band("highshelf", 9000, 0, 0.707)]),
    "soft_treble": ("Soft treble", [band("highpass", 30, 0, 0.707), band("lowshelf", 120, 0, 0.707),
                       band("peak", 350, 0), band("peak", 1000, 0),
                       band("peak", 3000, -1), band("highshelf", 9000, -4, 0.707)]),
    "bass_light": ("Bass light", [band("highpass", 75, 0, 0.707), band("lowshelf", 120, -4, 0.707),
                       band("peak", 350, -2), band("peak", 1000, 0),
                       band("peak", 3000, 1), band("highshelf", 9000, 0, 0.707)]),
})
ORDER = tuple(PRESETS)  # stable cycle order for the previous/next controls


def _num(value, low, high, default) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number)) if math.isfinite(number) else default


def clamp_band(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    kind = raw.get("type") if raw.get("type") in TYPES else "peak"
    return {"type": kind,
            "freq": _num(raw.get("freq"), FREQ_MIN, FREQ_MAX, 1000.0),
            "gain": _num(raw.get("gain"), -GAIN_MAX_DB, GAIN_MAX_DB, 0.0) if kind in _GAINED else 0.0,
            "q": _num(raw.get("q"), Q_MIN, Q_MAX, 0.707 if kind != "peak" else 1.0),
            "on": raw.get("on", True) not in _OFF}


def clamp(bands) -> list[dict]:
    """1..MAX_BANDS valid bands; a malformed or too-short curve falls back to flat."""
    if not isinstance(bands, (list, tuple)) or not (MIN_BANDS <= len(bands) <= MAX_BANDS):
        return [dict(b) for b in PRESETS[DEFAULT][1]]
    return [clamp_band(b) for b in bands]


def format_bands(bands) -> str:
    """Wire text for a curve: ``type freq gain q on|off`` per band, joined by `` | ``."""
    if not isinstance(bands, (list, tuple)) or not bands:
        return ""
    return " | ".join(f"{b['type']} {b['freq']:g} {b['gain']:g} {b['q']:g} {'on' if b['on'] else 'off'}"
                      for b in clamp(bands))


def parse_bands(value) -> list[dict]:
    """Strictly parse a curve from wire text or a band list; ``ValueError`` names the bad field.

    Unlike :func:`clamp`, an out-of-range number is refused so the editor can say what to fix.
    """
    if isinstance(value, (list, tuple)):
        rows = [[b.get("type"), b.get("freq"), b.get("gain"), b.get("q"), b.get("on", True)] if isinstance(b, dict)
                else [None] * 5 for b in value]
    elif isinstance(value, str) and len(value) <= 2000:
        rows = [part.split() for part in value.split("|")]
    else:
        raise ValueError("Enter the EQ bands as text such as: peak 1000 3 1 on | highpass 80 0 0.7 on")
    if not MIN_BANDS <= len(rows) <= MAX_BANDS:
        raise ValueError(f"Channel EQ needs {MIN_BANDS} to {MAX_BANDS} bands")
    bands = []
    for number, row in enumerate(rows, 1):
        if len(row) != 5:
            raise ValueError(f"Band {number} needs a type, frequency, gain, Q and on or off")
        kind, freq, gain, q, on = row
        if kind not in TYPES:
            raise ValueError(f"Band {number} type must be one of: {', '.join(TYPES)}")
        values = []
        for label, raw, low, high in (("frequency", freq, FREQ_MIN, FREQ_MAX), ("gain", gain, -GAIN_MAX_DB, GAIN_MAX_DB),
                                      ("Q", q, Q_MIN, Q_MAX)):
            try:
                number_ = float(raw)
            except (TypeError, ValueError, OverflowError):
                number_ = math.nan
            if isinstance(raw, bool) or not math.isfinite(number_) or not low <= number_ <= high:
                raise ValueError(f"Band {number} {label} must be from {low:g} to {high:g}")
            values.append(number_)
        if isinstance(on, str) and on.lower() in ("on", "off"):
            on = on.lower() == "on"
        if not isinstance(on, bool):
            raise ValueError(f"Band {number} must be on or off")
        bands.append({"type": kind, "freq": values[0], "gain": values[1] if kind in _GAINED else 0.0,
                      "q": values[2], "on": on})
    return bands


def normalize(name) -> str:
    return name if isinstance(name, str) and name in PRESETS else DEFAULT


def step_preset(name, step=1) -> str:
    """Neighbouring preset, wrapping; a custom or unknown curve steps from flat."""
    names = list(ORDER)
    at = names.index(name) if name in names else 0
    return names[(at + (1 if step >= 0 else -1)) % len(names)]


def bands_for(name, custom=None) -> list[dict]:
    return clamp(custom) if name == "custom" else clamp(PRESETS[normalize(name)][1])


def _active(b) -> bool:
    if not b["on"]:
        return False
    if b["type"] in _GAINED:
        return abs(b["gain"]) >= 0.05
    return True


def _biquad(b, rate):
    """RBJ cookbook coefficients ``(b0, b1, b2, a0, a1, a2)``, as FFmpeg's biquads use."""
    w0 = 2 * math.pi * min(b["freq"], rate * 0.499) / rate
    cos, alpha = math.cos(w0), math.sin(w0) / (2 * b["q"])
    kind = b["type"]
    if kind == "peak":
        a = 10 ** (b["gain"] / 40)
        return (1 + alpha * a, -2 * cos, 1 - alpha * a, 1 + alpha / a, -2 * cos, 1 - alpha / a)
    if kind in ("lowshelf", "highshelf"):
        a = 10 ** (b["gain"] / 40)
        beta = 2 * math.sqrt(a) * alpha
        if kind == "lowshelf":
            return (a * ((a + 1) - (a - 1) * cos + beta), 2 * a * ((a - 1) - (a + 1) * cos),
                    a * ((a + 1) - (a - 1) * cos - beta), (a + 1) + (a - 1) * cos + beta,
                    -2 * ((a - 1) + (a + 1) * cos), (a + 1) + (a - 1) * cos - beta)
        return (a * ((a + 1) + (a - 1) * cos + beta), -2 * a * ((a - 1) + (a + 1) * cos),
                a * ((a + 1) + (a - 1) * cos - beta), (a + 1) - (a - 1) * cos + beta,
                2 * ((a - 1) - (a + 1) * cos), (a + 1) - (a - 1) * cos - beta)
    if kind == "highpass":
        return ((1 + cos) / 2, -(1 + cos), (1 + cos) / 2, 1 + alpha, -2 * cos, 1 - alpha)
    return ((1 - cos) / 2, 1 - cos, (1 - cos) / 2, 1 + alpha, -2 * cos, 1 - alpha)


def _band_sections(b, rate):
    """Biquad sections emitted for one band; pass filters are fixed 18 dB/oct.

    FFmpeg's biquad high/low-pass filter is one or two poles (6 dB/oct per pole).
    A first-order section plus a second-order Q=1 section gives a third-order
    Butterworth response: -3 dB at the corner and an 18 dB/oct asymptote.
    """
    if b["type"] not in ("highpass", "lowpass"):
        return [_biquad(b, rate)]
    w0 = 2.0 * math.pi * min(b["freq"], rate * 0.499) / rate
    pole = math.exp(-w0)
    if b["type"] == "highpass":
        first_gain = (1.0 + pole) / 2.0
        first = (first_gain, -first_gain, 0.0, 1.0, -pole, 0.0)
    else:
        first = (1.0 - pole, 0.0, 0.0, 1.0, -pole, 0.0)
    second = _biquad(dict(b, q=1.0), rate)
    return [first, second]


def _emitted_bands(name, custom) -> list[dict]:
    """Resolve active bands at the precision actually emitted to FFmpeg.

    Select active bands before quantisation to preserve the established bypass
    and edge semantics. Compute headroom and response from the same rounded
    frequency, gain and Q as the filter string, not the unrounded editor values.
    """
    return [dict(b, freq=float(f"{b['freq']:.1f}"), gain=float(f"{b['gain']:.1f}"),
                 q=float(f"{b['q']:.3f}")) for b in bands_for(name, custom) if _active(b)
            and not (b["type"] == "highpass" and b["freq"] <= FREQ_MIN)
            and not (b["type"] == "lowpass" and b["freq"] >= FREQ_MAX)]


_GRID = tuple(FREQ_MIN * (FREQ_MAX / FREQ_MIN) ** (i / 95) for i in range(96))
_HEADROOM_RATE = 48000


def _section_db(sections, freq, rate) -> float:
    """Summed magnitude (dB) of the cascaded biquads at ``freq`` Hz, before any preamp."""
    w = 2 * math.pi * _num(freq, 1.0, rate / 2 - 1.0, 1000.0) / rate
    z1 = complex(math.cos(w), -math.sin(w))
    z2 = z1 * z1
    total = 0.0
    for b0, b1, b2, a0, a1, a2 in sections:
        mag = abs((b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2))
        total += 20 * math.log10(max(mag, 1e-9))
    return total


def _cascade_peak_db(sections, centres, rate) -> float:
    """Peak of the cascade: coarse log grid plus band centres, then two zoom passes of 24
    points around the best frequency so narrow high-Q overshoot is not stepped over."""
    points = _GRID + centres
    scored = [(_section_db(sections, f, rate), f) for f in points]
    best, at = max(scored)
    span = (FREQ_MAX / FREQ_MIN) ** (1 / 95)
    for _ in range(2):
        lo, hi = at / span, at * span
        scored = [(_section_db(sections, lo * (hi / lo) ** (i / 23), rate), lo * (hi / lo) ** (i / 23))
                  for i in range(24)]
        top, where = max(scored)
        if top > best:
            best, at = top, where
        span = span ** (1 / 8)
    return best


def _peak_boost_db(bands, rate=_HEADROOM_RATE) -> float:
    """The larger of the biggest single boost and the peak of the whole cascade's
    steady-state response (stacked boosts and high-Q shelf overshoot included). A bounded 96-point log grid plus each
    band's own centre is evaluated; disjoint boosts keep the old largest-boost offset."""
    boost = max([0.0] + [b["gain"] for b in bands if b["type"] in _GAINED])
    if bands:
        sections = [section for b in bands for section in _band_sections(b, rate)]
        boost = max(boost, _cascade_peak_db(sections, tuple(b["freq"] for b in bands), rate))
    return boost


def _preamp_from_peak(peak: float) -> float:
    """Attenuate only what exceeds ``DRIVE_DB``; the limiter holds the ceiling below that."""
    excess = peak - DRIVE_DB
    return -round(excess, 1) if excess >= 0.05 else 0.0  # within 0.05 dB: emitted at 0.1 dB steps


def _preamp_db(bands, rate=_HEADROOM_RATE) -> float:
    return _preamp_from_peak(_peak_boost_db(bands, rate))


def headroom_db(name=DEFAULT, custom=None, bypass=False) -> float:
    """Preamp offset (dB): zero until the cascade's peak boost passes ``DRIVE_DB``."""
    return 0.0 if bypass else _preamp_db(_emitted_bands(name, custom))


def response_db(freqs, name=DEFAULT, custom=None, bypass=False, rate=48000) -> list[float]:
    """Magnitude (dB) of the exact chain ``filter_args`` emits, at each frequency in Hz.

    Computed from the same biquad design FFmpeg uses, headroom included, so a plot of it
    is the real response and not a sketch. Bypassed or neutral curves are exactly 0 dB.
    """
    emitted = [] if bypass else _emitted_bands(name, custom)
    if not emitted:
        return [0.0 for _ in freqs]
    sections = [section for b in emitted for section in _band_sections(b, rate)]
    preamp = _preamp_db(emitted)
    out = []
    for freq in freqs:
        total = preamp + _section_db(sections, freq, rate)
        out.append(total)
    return out


def filter_args(name=DEFAULT, custom=None, bypass=False, *, limiter: bool = True) -> list[str]:
    """FFmpeg ``-af`` fragments; neutral/bypassed is empty.

    Composed chains own their final limiter and pass limiter=False.
    """
    if bypass:
        return []
    bands = _emitted_bands(name, custom)
    peak = _peak_boost_db(bands)
    preamp = _preamp_from_peak(peak)
    chain = [f"volume={preamp:.1f}dB"] if preamp else []
    for b in bands:
        f, q = f"{b['freq']:.1f}", f"{b['q']:.3f}"
        if b["type"] == "peak":
            chain.append(f"equalizer=f={f}:t=q:w={q}:g={b['gain']:.1f}")
        elif b["type"] in ("lowshelf", "highshelf"):
            chain.append(f"{b['type']}=f={f}:t=q:w={q}:g={b['gain']:.1f}")
        elif b["type"] in ("highpass", "lowpass"):
            # A first-order plus Q=1 second-order cascade gives a real 18 dB/octave slope.
            # The saved Q remains intact for backwards compatibility, but pass Q is fixed.
            chain.append(f"{b['type']}=f={f}:p=1")
            chain.append(f"{b['type']}=f={f}:t=q:w=1.000")
        else:
            raise ValueError(f"unsupported EQ filter type: {b['type']}")
    if limiter and peak + preamp > 0.051:  # boost let through: never clip silently
        chain.append(LIMITER)
    return [HEADROOM_FORMAT, *chain] if chain else []
