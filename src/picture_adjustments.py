"""Bounded colour adjustments for encoded video (SC-103).

Colour helpers are pure; the explicit enhancement capability check runs only
synthetic frames. No GTK or user-media access.
All four controls are neutral by default, so existing pictures stay unchanged.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

CONFIG_KEY = "picture_by_file"

DEFAULTS = {
    "picture_brightness": 0.0,
    "picture_contrast": 1.0,
    "picture_saturation": 1.0,
    "picture_hue": 0.0,
}

BOUNDS = {
    "picture_brightness": (-0.5, 0.5),
    "picture_contrast": (0.5, 1.5),
    "picture_saturation": (0.0, 2.0),
    "picture_hue": (-180.0, 180.0),
}


def validated(key: str, value: object) -> float:
    """Normalise hostile settings to the neutral value, never clamp silently."""
    default = DEFAULTS[key]
    if type(value) not in (int, float):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    lower, upper = BOUNDS[key]
    return number if math.isfinite(number) and lower <= number <= upper else default


def settings(config: Mapping[str, object] | None) -> dict[str, float]:
    """Return a fresh, safely normalised picture configuration."""
    values = config if isinstance(config, Mapping) else {}
    return {key: validated(key, values.get(key, default))
            for key, default in DEFAULTS.items()}


def active(config: Mapping[str, object] | None) -> bool:
    values = settings(config)
    return any(value != DEFAULTS[key] for key, value in values.items())


def for_path(config: Mapping[str, object] | None, path: object | None) -> dict[str, float]:
    """Return effective settings for one film, overriding the global values.

    A per-film preset is optional; missing keys fall back to the global
    controls, so an old preset never freezes unrelated settings.
    """
    values = settings(config)
    if path is None or not isinstance(config, Mapping):
        return values
    presets = config.get(CONFIG_KEY)
    preset = presets.get(str(path)) if isinstance(presets, Mapping) else None
    if isinstance(preset, Mapping):
        for key in DEFAULTS:
            if key in preset:
                values[key] = validated(key, preset[key])
    return values


def filters(config: Mapping[str, object] | None) -> list[str]:
    """Generate argument-safe FFmpeg filters; no shell interpolation.

    FFmpeg eq uses brightness (-1..1), contrast and saturation;
    hue=h uses degrees. Place this chain before subtitle overlays so
    captions retain their intended colours.
    """
    values = settings(config)
    if not active(values):
        return []
    brightness = values["picture_brightness"]
    contrast = values["picture_contrast"]
    saturation = values["picture_saturation"]
    hue = values["picture_hue"]
    chain: list[str] = []
    if (brightness, contrast, saturation) != (0.0, 1.0, 1.0):
        chain.append(
            f"eq=brightness={brightness:g}:contrast={contrast:g}:saturation={saturation:g}"
        )
    if hue != 0.0:
        chain.append(f"hue=h={hue:g}")
    return chain


# Fixed, conservative CPU graphs. Denoise before deband and sharpen last.
_ENHANCEMENT_FILTERS = {
    "sharpen": "unsharp=5:5:0.35:5:5:0",
    "denoise": "hqdn3d=1.5:1.0:2.0:1.5",
    "deband": "deband=1thr=0.012:2thr=0.012:3thr=0.012:4thr=0.012:range=8:direction=0",
}
ENHANCEMENT_PRESETS = {
    "off": (),
    "sharpen": ("sharpen",),
    "denoise": ("denoise",),
    "deband": ("deband",),
    "restore": ("denoise", "deband", "sharpen"),
}


ENHANCEMENT_KEY = "picture_enhancement"


def _preset(value: object) -> str | None:
    return value if isinstance(value, str) and value in ENHANCEMENT_PRESETS else None


def enhancement_preset(config: Mapping[str, object] | None, path: object | None = None) -> str:
    """Effective preset for one film: per-film override, else global, else ``off``.

    Unknown or non-string values never override a valid outer choice.
    """
    if not isinstance(config, Mapping):
        return "off"
    chosen = _preset(config.get(ENHANCEMENT_KEY)) or "off"
    presets = config.get(CONFIG_KEY)
    preset = presets.get(str(path)) if path is not None and isinstance(presets, Mapping) else None
    if isinstance(preset, Mapping):
        chosen = _preset(preset.get(ENHANCEMENT_KEY)) or chosen
    return chosen


def direct_play_allowed(config: Mapping[str, object] | None, path: object | None = None) -> bool:
    """True when the file can be sent untouched: no colour change, no enhancement."""
    return enhancement_preset(config, path) == "off" and not active(for_path(config, path))


@dataclass(frozen=True)
class EnhancementPlan:
    """A CPU graph that passed a synthetic smoke check, or explicit bypass."""

    filters: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class GpuStatus:
    """Whether this FFmpeg can initialise a Vulkan libplacebo graph; CPU is the fallback."""

    available: bool = False
    reason: str = ""
