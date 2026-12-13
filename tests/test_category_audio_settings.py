"""Category tests: every audio setting is validated, shown, helped and reaches the chain (#7104).

Members come from ``dialogue_compressor.RANGES`` / ``PRESETS`` / ``PROFILES``, so a new control
fails here until it is range-safe, on the page, explained and wired into the FFmpeg filter.
"""
from __future__ import annotations

import math

import pytest

import dialogue_compressor as dc
import portal
import portal_audio_panel as panel

PAGE = portal._page().decode("utf-8")
BASE = dc.settings_for("broadcast")
# A distinct in-range value per key, far enough from BASE to change the rounded filter text.
def _moved(key):
    low, high, _ = dc.RANGES[key]
    return low if abs(BASE[key] - low) > abs(high - BASE[key]) else high


@pytest.mark.parametrize("key", list(dc.RANGES))
def test_every_setting_has_a_safe_default_unit_page_control_and_help(key):
    low, high, default = dc.RANGES[key]
    assert low <= default <= high
    assert key in dc.UNITS, f"{key} has no display unit"
    assert dc.config_key(key) in PAGE, f"{key} is not on the served page"
    assert dc.config_key(key) in panel.COMPRESSOR_USAGE, f"{key} has no plain-language help"


@pytest.mark.parametrize("key", list(dc.RANGES))
def test_every_setting_reaches_the_ffmpeg_filter(key):
    before = dc.filter_args(BASE)
    after = dc.filter_args({**BASE, key: _moved(key)})
    assert before != after, f"changing {key} does not change the emitted audio chain"


@pytest.mark.parametrize("key", list(dc.RANGES))
@pytest.mark.parametrize("hostile", [float("nan"), float("inf"), -float("inf"), "x", None, True, 1e9, -1e9])
def test_hostile_values_clamp_into_range(key, hostile):
    value = dc.clamp({key: hostile})[key]
    low, high, _ = dc.RANGES[key]
    assert math.isfinite(value) and low <= value <= high


@pytest.mark.parametrize("key", list(dc.RANGES))
def test_saved_config_round_trips(key):
    low, high, _ = dc.RANGES[key]
    mid = (low + high) / 2
    assert dc.custom_from_config({dc.config_key(key): mid})[key] == pytest.approx(mid)


@pytest.mark.parametrize("name", list(dc.PRESETS))
def test_every_preset_is_in_range_labelled_and_active(name):
    label, values = dc.PRESETS[name]
    assert label.strip()
    assert set(values) <= set(dc.RANGES), "preset names an unknown setting"
    for key, value in values.items():
        low, high, _ = dc.RANGES[key]
        assert low <= value <= high, f"{name}.{key}={value} outside {low}..{high}"
    assert not dc.is_neutral(dc.settings_for(name)) and dc.filter_args(dc.settings_for(name))
    assert name in PAGE, f"preset {name} is not offered on the page"


@pytest.mark.parametrize("profile", dc.PROFILES)
def test_every_profile_builds_a_filter_or_is_original(profile):
    args = dc.profile_args(profile, BASE)
    assert (args == []) == (profile == "original")
    target = dc.PROFILE_PRESET.get(profile)
    assert target is None or target in dc.PRESETS or target == dc.CUSTOM
