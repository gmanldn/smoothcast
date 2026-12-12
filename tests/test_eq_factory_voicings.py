"""Factory EQ voicings and bounded response preparation (#6424)."""
import math
from pathlib import Path
import sys
import shutil
import struct
import subprocess
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import parametric_eq as eq

LEGACY = ("flat", "speech", "warm_vocal", "bass_boost", "bright", "night")
ADDED = ("cinema", "acoustic", "rock", "electronic", "classical", "jazz",
         "small_speakers", "soft_treble", "bass_light")
PROBES = (63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)


def test_factory_inventory_is_backward_compatible():
    assert eq.ORDER[:len(LEGACY)] == LEGACY
    assert set(ADDED) <= set(eq.ORDER)
    assert len(eq.ORDER) == len(set(eq.ORDER))
    assert set(eq.ORDER) == set(eq.PRESETS)
    assert len({label for label, _ in eq.PRESETS.values()}) == len(eq.ORDER)


@pytest.mark.parametrize("name", LEGACY + ADDED)
def test_each_factory_preset_roundtrips_and_bypasses(name):
    label, raw = eq.PRESETS[name]
    assert label and eq.normalize(name) == name
    assert eq.MIN_BANDS <= len(raw) <= eq.MAX_BANDS
    assert eq.bands_for(name) == raw
    assert eq.clamp(raw) == raw
    assert eq.filter_args(name) == eq.filter_args("custom", raw)
    assert eq.filter_args(name, bypass=True) == []
    assert eq.response_db(PROBES, name, bypass=True) == [0.0] * len(PROBES)
    response = eq.response_db(PROBES, name)
    assert all(math.isfinite(v) for v in response)
    if name != "flat":
        assert max(response) - min(response) > 0.5
    else:
        assert response == [0.0] * len(PROBES)
    snapshot = [dict(band) for band in raw]
    edited = eq.bands_for(name)
    edited[0]["freq"] = 9999
    assert eq.bands_for(name) == snapshot
    assert raw == snapshot
    assert eq.step_preset(eq.step_preset(name, 1), -1) == name


def test_purpose_specific_curves_are_audibly_distinct():
    curves = {name: tuple(round(v, 1) for v in eq.response_db(PROBES, name))
              for name in LEGACY + ADDED}
    assert len(set(curves.values())) == len(curves)
    for name in ("cinema", "small_speakers", "bass_light"):
        c = curves[name]
        assert c[5] > c[0] + 2, name
    assert curves["soft_treble"][-1] < curves["soft_treble"][4] - 2
    assert curves["electronic"][0] > curves["electronic"][4] + 2


@pytest.mark.parametrize("count", [1, 64, 512])
def test_response_prepares_curve_once_regardless_of_bin_count(count):
    with patch.object(eq, "bands_for", wraps=eq.bands_for) as prepare:
        result = eq.response_db([1000] * count, "speech")
        assert prepare.call_count == 1
    assert len(result) == count
    assert result == [result[0]] * count


def test_bypass_does_not_prepare_curve():
    with patch.object(eq, "bands_for", side_effect=AssertionError("unexpected preparation")):
        assert eq.response_db(PROBES, "speech", bypass=True) == [0.0] * len(PROBES)
        assert eq.filter_args("speech", bypass=True) == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("name", LEGACY + ADDED)
def test_factory_curve_matches_real_ffmpeg_at_representative_frequencies(name):
    # One low-amplitude multitone render per preset, rather than a subprocess per bin.
    # Integer-Hz tones are orthogonal over the final one-second measurement window.
    rate, amplitude = 48000, 0.025
    probes = (125, 1000, 4000, 12000)
    expression = "+".join(f"{amplitude}*sin(2*PI*{f}*t)" for f in probes)
    command = ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
               f"aevalsrc={expression}:s={rate}:d=2", "-af",
               ",".join(eq.filter_args(name) or ["anull"]),
               "-f", "f32le", "-ac", "1", "-"]
    result = subprocess.run(command, capture_output=True, check=True, timeout=20)
    samples = struct.unpack(f"<{len(result.stdout) // 4}f", result.stdout)[-rate:]
    assert len(samples) == rate
    for freq, expected in zip(probes, eq.response_db(probes, name)):
        phase = 2 * math.pi * freq / rate
        real = sum(value * math.cos(phase * n) for n, value in enumerate(samples))
        imag = sum(value * math.sin(phase * n) for n, value in enumerate(samples))
        measured = 20 * math.log10(2 * math.hypot(real, imag) / (rate * amplitude))
        assert measured == pytest.approx(expected, abs=0.5), (name, freq)
