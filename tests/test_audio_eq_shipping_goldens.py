"""Measure shipping EQ presets and preserve the canonical dynamics path (Refs #9495)."""
from __future__ import annotations

import math
import shutil
import struct
import subprocess

import pytest

import audio_chain
import parametric_eq as eq


def test_boosted_eq_composition_has_one_final_limiter():
    custom = [eq.band("peak", 1000, 9)] + [eq.band()] * 5
    standalone = eq.filter_args("custom", custom)
    assert standalone[-1] == eq.LIMITER
    opts = dict(eq_name="custom", eq_custom=custom, deess=0.5,
                compressor={"threshold_db": -24, "ratio": 3})
    chain = audio_chain.from_settings(**opts)
    assert chain.count(eq.LIMITER) == 1
    assert chain[-1] == eq.LIMITER
    kinds = [part.split("=")[0] for part in chain]
    assert kinds.index("equalizer") < kinds.index("deesser") < kinds.index("acompressor")
    assert audio_chain.from_settings(**opts, limiter=False) == chain[:-1]


FREQUENCIES = (31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
RATE = 48000


def _rms(filters, freq):
    data = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         f"sine=frequency={freq}:sample_rate={RATE}:duration=2",
         "-af", ",".join(filters or ["anull"]), "-f", "f32le", "-ac", "1", "-"],
        capture_output=True, check=True, timeout=15).stdout
    # Steady state, including any limiter look-ahead. Low-level sine avoids compression.
    samples = struct.unpack(f"<{len(data) // 4}f", data)
    tail = samples[-RATE:]
    assert len(tail) == RATE and all(math.isfinite(v) for v in tail)
    return math.sqrt(sum(v * v for v in tail) / len(tail))


@pytest.fixture(scope="module")
def baseline():
    return {freq: _rms([], freq) for freq in FREQUENCIES}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("name", eq.ORDER)
def test_shipping_preset_matches_measured_response(name, baseline):
    filters = eq.filter_args(name)
    for freq, expected in zip(FREQUENCIES, eq.response_db(FREQUENCIES, name)):
        measured = 20 * math.log10(_rms(filters, freq) / baseline[freq])
        assert abs(measured - expected) < 0.5, (name, freq, measured, expected)
