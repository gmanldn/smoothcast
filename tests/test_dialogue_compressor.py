"""Dialogue compressor model (#6225): validation plus measured decoded output through real FFmpeg."""
from __future__ import annotations

import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import dialogue_compressor as dc

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
RATE = 16000


def test_defaults_and_original_profile_emit_no_filter():
    assert dc.filter_args() == []
    assert dc.profile_args("original") == []
    assert dc.profile_args("nonsense") == []
    assert dc.filter_args({"ratio": 1, "threshold_db": -30}) == []


def test_malformed_and_out_of_range_values_are_clamped():
    values = dc.clamp({"ratio": "x", "threshold_db": -500, "mix": float("nan"), "attack_ms": 1e9,
                       "makeup_db": None, "output_gain_db": float("inf")})
    for key, (low, high, default) in dc.RANGES.items():
        assert low <= values[key] <= high
    assert values["ratio"] == 1.0 and values["threshold_db"] == -60.0 and values["mix"] == 1.0
    assert dc.clamp("junk") == dc.clamp(None)


def test_profiles_and_presets_build_a_compressor_then_gain_then_limiter():
    args = dc.profile_args("dialogue")
    assert args[0].startswith("acompressor=") and args[-1] == dc.LIMITER
    assert dc.profile_args("night")[0].startswith("acompressor=threshold=-30.0dB")
    assert dc.settings_for("warm")["mix"] == 0.8
    gain_only = dc.filter_args({"output_gain_db": 3})
    assert gain_only == ["volume=3.0dB", dc.LIMITER]
    assert dc.filter_args({"output_gain_db": 3}, limiter=False) == ["volume=3.0dB"]


def _decoded_peak(filters, amplitude):
    # lavfi sine peaks at 0.125, so amplitude is scaled by 8 to be the true peak.
    source = f"sine=frequency=440:sample_rate={RATE}:duration=1.5"
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
           "-af", ",".join([f"volume={amplitude * 8}"] + filters), "-f", "s16le", "-ac", "1", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True).stdout
    values = struct.unpack(f"<{len(data) // 2}h", data)
    tail = values[len(values) // 2:]  # after attack/release settle
    return max(abs(v) for v in tail) / 32768.0, len(values)


def _db(x):
    return 20 * math.log10(x)


@needs_ffmpeg
def test_compressor_reduces_loud_dynamics_but_not_quiet_signal():
    settings = dict(threshold_db=-24, ratio=4, attack_ms=1, release_ms=50, knee_db=0, makeup_db=0)
    loud_in, _ = _decoded_peak([], 0.5)
    loud_out, _ = _decoded_peak(dc.filter_args(settings, limiter=False), 0.5)
    quiet_in, _ = _decoded_peak([], 0.02)
    quiet_out, _ = _decoded_peak(dc.filter_args(settings, limiter=False), 0.02)
    assert _db(loud_in) - _db(loud_out) > 6          # 4:1 above -24 dB removes well over 6 dB
    assert abs(_db(quiet_in) - _db(quiet_out)) < 0.5  # below threshold stays untouched


@needs_ffmpeg
def test_output_gain_and_makeup_are_measured_and_limiter_prevents_clipping():
    base, _ = _decoded_peak([], 0.1)
    gained, _ = _decoded_peak(dc.filter_args({"output_gain_db": 6}, limiter=False), 0.1)
    assert abs((_db(gained) - _db(base)) - 6.0) < 0.5
    hot, _ = _decoded_peak(dc.filter_args({"output_gain_db": 12}, limiter=True), 0.8)
    assert hot <= 0.92                                # alimiter ceiling, never full-scale
    unlimited, _ = _decoded_peak(dc.filter_args({"output_gain_db": 12}, limiter=False), 0.8)
    assert unlimited >= 0.99


@needs_ffmpeg
def test_wet_dry_mix_blends_between_dry_and_fully_compressed():
    base = dict(threshold_db=-24, ratio=8, attack_ms=1, release_ms=50)
    levels = {m: _decoded_peak(dc.filter_args({**base, "mix": m}, limiter=False), 0.5)[0]
              for m in (0.0, 0.5, 1.0)}
    dry, _ = _decoded_peak([], 0.5)
    assert abs(levels[0.0] - dry) < 0.02
    assert levels[1.0] < levels[0.5] < levels[0.0]


@needs_ffmpeg
def test_processing_keeps_duration_so_audio_sync_is_unchanged():
    _, plain = _decoded_peak([], 0.3)
    _, processed = _decoded_peak(dc.profile_args("dialogue"), 0.3)
    assert plain == processed


# Persisted Custom compressor model (#6225): flat compressor_* config keys round-trip.
FIXTURE = dict(threshold_db=-18, ratio=3, attack_ms=10, release_ms=120, knee_db=6,
               makeup_db=4.5, mix=1.0)


def test_custom_fixture_roundtrips_through_config_settings_and_filter():
    import config_defaults
    import settings
    cfg = {"compressor_preset": "custom",
           **{dc.config_key(k): v for k, v in FIXTURE.items()}}
    audio = settings.AudioSettings.from_config(cfg)
    values = audio.compressor_values()
    assert {k: values[k] for k in FIXTURE} == {k: float(v) for k, v in FIXTURE.items()}
    args = dc.filter_args(values)
    assert "threshold=-18.0dB:ratio=3.00:attack=10.0:release=120.0" in args[0]
    assert "mix=1.00" in args[0]
    # The fixture is not a forced default: the shipped preset is.
    assert config_defaults.DEFAULTS["compressor_preset"] == dc.DEFAULT_PRESET
    assert settings.AudioSettings().compressor_values() == dc.settings_for(dc.DEFAULT_PRESET)


def test_custom_settings_clamp_malformed_values_and_named_presets_ignore_them():
    import settings
    bad = settings.AudioSettings.from_config({
        "compressor_preset": "custom", "compressor_ratio": 999, "compressor_threshold_db": "x",
        "compressor_mix": True, "compressor_attack_ms": float("nan")})
    values = bad.compressor_values()
    assert values["ratio"] == 20.0 and values["threshold_db"] == 0.0 and values["mix"] == 1.0
    assert values["attack_ms"] == 20.0
    named = settings.AudioSettings.from_config({"compressor_preset": "warm", "compressor_ratio": 9})
    assert named.compressor_values() == dc.settings_for("warm")
    assert settings.AudioSettings.from_config({"compressor_preset": "legacy"}).compressor_values() is None
    assert (settings.AudioSettings.from_config({"compressor_preset": "bogus"}).compressor_values()
            == dc.settings_for(dc.DEFAULT_PRESET))


def test_catalog_exposes_every_custom_value_with_units_and_ranges():
    import settings_catalog
    shipped = dc.settings_for(dc.DEFAULT_PRESET)  # Custom starts from the default preset
    for name, (low, high, _neutral) in dc.RANGES.items():
        entry = settings_catalog.HOST_CONTROLS[dc.config_key(name)]
        assert (entry["min"], entry["max"], entry["default"]) == (low, high, shipped[name])
        assert entry.get("unit", "") == dc.UNITS[name]
    assert ("Custom", "custom") in settings_catalog.HOST_CONTROLS["compressor_preset"]["choices"]
