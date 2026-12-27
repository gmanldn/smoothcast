"""Factory compressor transfer curves: real FFmpeg DSP goldens (Refs #9404)."""
from __future__ import annotations

import math
import shutil
import struct
import subprocess

import pytest

import dialogue_compressor as dc


RATE = 16000
NEEDS_FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _measured_gain(filters, input_db):
    amplitude = 10 ** (input_db / 20)
    # Bipolar square wave: peak and RMS agree, so the detector's level is
    # unambiguous; measure after attack/release have settled. Float PCM
    # avoids quantisation and accidental integer clipping.
    source = (f"aevalsrc={amplitude}*if(lt(mod(t*1000\\,1)\\,0.5)"
              f"\\,1\\,-1):s={RATE}:d=2")
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
         "-af", ",".join(filters or ["anull"]), "-f", "f32le", "-ac", "1", "-"],
        capture_output=True, check=True, timeout=15)
    pcm = struct.unpack(f"<{len(result.stdout) // 4}f", result.stdout)
    tail = pcm[-RATE // 2:]
    assert len(tail) == RATE // 2 and all(math.isfinite(v) for v in tail)
    rms = math.sqrt(sum(v * v for v in tail) / len(tail))
    return 20 * math.log10(rms / amplitude)


@NEEDS_FFMPEG
@pytest.mark.parametrize("name", tuple(dc.PRESETS))
def test_factory_compressor_matches_model_at_five_input_levels(name):
    values = dc.settings_for(name)
    threshold = values["threshold_db"]
    chain = dc.filter_args(values, limiter=False)
    assert any(part.startswith("acompressor=") for part in chain)
    for level in (-48, threshold - 6, threshold, threshold + 6, -3):
        expected = dc.static_gain_db(values, level) + values["output_gain_db"]
        actual = _measured_gain(chain, level)
        assert abs(actual - expected) <= 1.0, (name, level, actual, expected)


@NEEDS_FFMPEG
def test_custom_makeup_mix_and_output_gain_compose_in_signal_path():
    values = dc.clamp({"threshold_db": -24, "ratio": 4, "attack_ms": 5,
                       "release_ms": 120, "knee_db": 6, "mix": 0.35,
                       "makeup_db": 4, "output_gain_db": -3})
    for level in (-40, -24, -8):
        measured = _measured_gain(dc.filter_args(values, limiter=False), level)
        expected = dc.static_gain_db(values, level) + values["output_gain_db"]
        assert abs(measured - expected) <= 1.0
    # Negative control: bypassing the processor cannot reproduce its
    # measured high-level gain. A no-op or disconnected filter fails.
    assert abs(_measured_gain([], -8) - expected) > 2.0
