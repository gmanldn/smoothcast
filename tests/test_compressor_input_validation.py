"""Malformed compressor controls must not break audio filter construction (#9849)."""
import shutil
import subprocess

import pytest

import dialogue_compressor as dc


@pytest.mark.parametrize("key", list(dc.RANGES))
@pytest.mark.parametrize("bad", [True, False, 10**400, -(10**400), float("nan"),
                                 float("inf"), "invalid", None, [], {}],
                         ids=["true", "false", "huge", "negative-huge", "nan",
                              "inf", "text", "null", "list", "object"])
def test_malformed_control_uses_its_default(key, bad):
    assert dc.clamp({key: bad})[key] == dc.RANGES[key][2]


@pytest.mark.parametrize("key", list(dc.RANGES))
def test_persisted_oversized_control_uses_default(key):
    assert dc.custom_from_config({dc.config_key(key): 10**400}) == dc.clamp(None)


@pytest.mark.parametrize("preset", [[], {}, ["warm"], None, False, 42, "unknown"])
def test_unknown_preset_uses_custom_fallback(preset):
    custom = {"threshold_db": "-18", "ratio": "4", "mix": 0.5}
    assert dc.settings_for(preset, custom) == dc.clamp(custom)


def test_valid_presets_numeric_strings_and_clamping_are_unchanged():
    assert dc.settings_for("warm", {"ratio": 20}) == dc.clamp(dc.PRESETS["warm"][1])
    assert dc.clamp({"ratio": "4", "threshold_db": -100, "attack_ms": 1e9}) == {
        **dc.clamp(None), "ratio": 4, "threshold_db": -60, "attack_ms": 2000,
    }


def test_corrupt_controls_do_not_disable_valid_compression():
    config = {"threshold_db": -24, "ratio": 4, "mix": False, "attack_ms": 10**400}
    assert dc.filter_args(config) == dc.filter_args({"threshold_db": -24, "ratio": 4})
    assert dc.filter_args(config)[0].startswith("acompressor=")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_sanitised_filter_graph_runs_on_real_audio():
    chain = dc.filter_args({"threshold_db": -24, "ratio": 4,
                            "mix": False, "attack_ms": 10**400, "output_gain_db": 3})
    assert chain[0].startswith("acompressor=") and chain[-1] == dc.LIMITER
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "sine=frequency=1000:sample_rate=48000:duration=0.25",
         "-af", ",".join(chain), "-f", "null", "-"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
