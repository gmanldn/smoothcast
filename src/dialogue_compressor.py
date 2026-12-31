"""Fully adjustable dialogue compressor model and FFmpeg filter builder (#6225). Pure: no I/O.

Every value is validated and clamped to a range FFmpeg's ``acompressor`` accepts, so a bad
setting can never produce an invalid filter graph. Missing values are neutral, and the
"original" profile emits no filter, leaving the audio chain byte-identical. Output gain is a
separate ``volume`` stage after the compressor and an optional safety limiter follows it.
"""
from __future__ import annotations

import math

LIMITER = "alimiter=limit=0.89:level=disabled"
# name -> (lower, upper, default); units in the key comments.
RANGES: dict[str, tuple[float, float, float]] = {
    "threshold_db": (-60.0, 0.0, 0.0),    # dB; 0 dB never engages
    "ratio": (1.0, 20.0, 1.0),            # :1; 1 is transparent
    "attack_ms": (0.1, 2000.0, 20.0),
    "release_ms": (1.0, 9000.0, 250.0),
    "knee_db": (0.0, 12.0, 0.0),          # soft-knee width; 0 is a hard knee
    "mix": (0.0, 1.0, 1.0),               # wet fraction; 0 is fully dry
    "makeup_db": (0.0, 24.0, 0.0),
    "output_gain_db": (-24.0, 12.0, 0.0),
}
PRESETS: dict[str, tuple[str, dict[str, float]]] = {
    # The shipped default (#10598): adverts and shoot-outs stay near the dialogue level.
    "dialogue_spikes": ("Dialogue and spikes", dict(threshold_db=-28, ratio=5, attack_ms=5, release_ms=300,
                                                    knee_db=6, mix=1.0, makeup_db=7)),
    "broadcast": ("Broadcast", dict(threshold_db=-24, ratio=3.5, attack_ms=10, release_ms=180,
                                    knee_db=3, mix=1.0, makeup_db=4)),
    "warm": ("Warm", dict(threshold_db=-20, ratio=2.0, attack_ms=30, release_ms=300,
                          knee_db=6, mix=0.8, makeup_db=2)),
    "cinema": ("Cinema", dict(threshold_db=-15, ratio=2.5, attack_ms=25, release_ms=350,
                                knee_db=4, mix=0.85, makeup_db=2)),
    "late_night": ("Late night", dict(threshold_db=-32, ratio=5, attack_ms=5, release_ms=250,
                                      knee_db=6, mix=1.0, makeup_db=5)),
    "spoken_word": ("Spoken word", dict(threshold_db=-26, ratio=4, attack_ms=8, release_ms=120,
                                        knee_db=3, mix=1.0, makeup_db=4)),
    "music_gentle": ("Music gentle", dict(threshold_db=-12, ratio=1.5, attack_ms=40, release_ms=400,
                                          knee_db=4, mix=0.6, makeup_db=1)),
}
CUSTOM = "custom"
DEFAULT_PRESET = "dialogue_spikes"
# Config key and display unit for each adjustable value (the saved Custom preset, #6225).
UNITS = {"threshold_db": "dB", "ratio": ":1", "attack_ms": "ms", "release_ms": "ms",
         "knee_db": "dB", "mix": "", "makeup_db": "dB", "output_gain_db": "dB"}
PROFILES = ("original", "dialogue", "night")
PROFILE_PRESET = {"dialogue": DEFAULT_PRESET, "night": "custom"}
# One stereo-linked step firmer than the default, for low-volume viewing (#10598).
NIGHT = dict(threshold_db=-30, ratio=8, attack_ms=3, release_ms=350, knee_db=6, makeup_db=7)


def clamp(settings) -> dict[str, float]:
    """All eight values, finite and in range; missing or malformed entries use the default."""
    source = settings if isinstance(settings, dict) else {}
    out = {}
    for key, (low, high, default) in RANGES.items():
        raw = source.get(key, default)
        try:
            value = default if isinstance(raw, bool) else float(raw)
        except (TypeError, ValueError, OverflowError):
            value = default
        out[key] = max(low, min(high, value)) if math.isfinite(value) else default
    return out


def config_key(name: str) -> str:
    return "compressor_" + name


def custom_from_config(cfg) -> dict[str, float]:
    """The saved Custom values from flat ``compressor_*`` config keys, clamped."""
    source = cfg if isinstance(cfg, dict) else {}
    return clamp({name: source.get(config_key(name)) for name in RANGES
                  if isinstance(source.get(config_key(name)), (int, float))
                  and not isinstance(source.get(config_key(name)), bool)})


def settings_for(preset, custom=None) -> dict[str, float]:
    """A named preset's values, or the caller's ``custom`` values for any other name."""
    if isinstance(preset, str) and preset in PRESETS:
        return clamp(PRESETS[preset][1])
    return clamp(custom)


def is_neutral(settings) -> bool:
    values = clamp(settings)
    return values["ratio"] <= 1.0 or values["threshold_db"] >= 0.0 or values["mix"] <= 0.0


def static_gain_db(settings, input_db: float) -> float:
    """Steady-state gain change (dB, makeup and mix included, output gain excluded) for a tone at
    ``input_db`` dBFS: the textbook soft-knee curve that acompressor's static response follows."""
    values = clamp(settings)
    if is_neutral(values):
        return 0.0
    over, knee, slope = input_db - values["threshold_db"], values["knee_db"], 1 - 1 / values["ratio"]
    if knee > 0 and abs(over) <= knee / 2:
        reduction = slope * (over + knee / 2) ** 2 / (2 * knee)
    else:
        reduction = slope * over if over > 0 else 0.0
    wet = 10 ** ((values["makeup_db"] - reduction) / 20.0)
    return 20 * math.log10(values["mix"] * wet + (1 - values["mix"]))


def filter_args(settings=None, limiter: bool = True) -> list[str]:
    """FFmpeg ``-af`` fragments; empty when the processor would do nothing."""
    values = clamp(settings)
    chain = []
    if not is_neutral(values):
        # link=maximum: the louder channel sets the gain for both. FFmpeg's default averages them,
        # which lets a one-sided gunshot or advert through up to 4 dB louder (#10598).
        # acompressor takes knee as a linear factor (1..8); map the dB width onto it.
        knee = 10 ** (values["knee_db"] / 20.0) if values["knee_db"] else 1.0
        chain.append(
            f"acompressor=threshold={values['threshold_db']:.1f}dB:ratio={values['ratio']:.2f}"
            f":attack={values['attack_ms']:.1f}:release={values['release_ms']:.1f}"
            f":knee={min(8.0, knee):.2f}:makeup={10 ** (values['makeup_db'] / 20.0):.3f}"
            f":mix={values['mix']:.2f}:link=maximum")
    if abs(values["output_gain_db"]) >= 0.05:
        chain.append(f"volume={values['output_gain_db']:.1f}dB")
    if chain and limiter:
        chain.append(LIMITER)
    return chain


def profile_args(profile, custom=None, limiter: bool = True) -> list[str]:
    """Filters for Original / Dialogue / Night; anything unknown is Original."""
    if profile == "dialogue":
        return filter_args(settings_for(DEFAULT_PRESET), limiter)
    if profile == "night":
        return filter_args(NIGHT, limiter)
    return filter_args(custom, limiter) if profile == "custom" else []
