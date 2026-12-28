"""Parallel compressor makeup must not masquerade as gain reduction (#9839)."""
import math
import shutil
import subprocess

import pytest

import live_levels


@pytest.mark.parametrize(("mix", "gain"), [(0, 1), (0.25, 1.25), (0.5, 1.5), (0.8, 1.8), (1, 2)])
def test_parallel_static_gain_matches_reference_and_fallback(mix, gain):
    chain = [f"acompressor=makeup=2:mix={mix}", "volume=3dB", "alimiter=limit=0.89"]
    stage = live_levels.compressor_stage(chain)
    expected_db = 20 * math.log10(gain)
    assert stage["makeup_db"] == pytest.approx(expected_db)
    assert stage["output_gain_db"] == 3
    assert live_levels.reference_chain(chain) == [f"volume={gain:.4f}", "volume=3dB"]
    assert live_levels._gain_reduction(expected_db + 3, stage) == 0
    assert live_levels._gain_reduction(expected_db + 3 - 2, stage) == 2


@pytest.mark.parametrize("args", [
    "makeup=nan", "makeup=inf", "makeup=0", "makeup=-1",
    "makeup=0.5", "makeup=65", "makeup=bad", "mix=nan",
    "mix=inf", "mix=-0.1", "mix=1.1", "mix=bad",
])
def test_invalid_compressor_options_never_declare_static_gain(args):
    chain = ["acompressor=" + args]
    assert live_levels.compressor_stage(chain) is None
    assert live_levels.reference_chain(chain) is None


@pytest.mark.parametrize("output", [["volume=nandB"], ["volume=infdB"],
                                   ["volume=1e308dB", "volume=1e308dB"]])
def test_nonfinite_output_gain_is_not_a_declared_stage(output):
    assert live_levels.compressor_stage(["acompressor=makeup=2"] + output) is None


def test_overflowing_stage_metadata_does_not_break_meter():
    assert live_levels._gain_reduction(-10, {"makeup_db": 10**400, "output_gain_db": 0}) is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_parallel_fallback_matches_a_real_uncompressed_tone():
    def rms(chain):
        run = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-f", "lavfi", "-i",
             "aevalsrc=sin(2*PI*1000*t)*0.01:s=48000:d=1",
             "-af", ",".join(chain + ["astats"]), "-f", "null", "-"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        return float(run.stderr.rsplit("RMS level dB:", 1)[1].split()[0])

    chain = ["acompressor=threshold=0.5:ratio=4:makeup=2:mix=0.5"]
    measured_gain = rms(chain) - rms([])
    stage = live_levels.compressor_stage(chain)
    assert stage["makeup_db"] == pytest.approx(measured_gain, abs=0.02)
    assert live_levels._gain_reduction(measured_gain, stage) == 0
    assert rms(live_levels.reference_chain(chain)) == pytest.approx(rms(chain), abs=0.02)
