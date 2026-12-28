"""Measure what the shipping loudness choices do to real sound (#9404)."""
from __future__ import annotations

import functools
import re
import shutil
import subprocess

import pytest

import loudness

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
SECONDS = 20  # one-pass loudnorm needs a few seconds to settle; the target is for the whole programme


@functools.lru_cache
def _integrated(filters: tuple[str, ...], source_db: float) -> tuple[float, float]:
    """Integrated loudness (LUFS) and true peak (dBFS) of steady pink noise after *filters*."""
    log = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-f", "lavfi", "-i",
         f"anoisesrc=color=pink:seed=9404:sample_rate=48000:duration={SECONDS}:amplitude=0.5",
         "-af", ",".join([f"volume={source_db}dB", "aformat=channel_layouts=stereo", *filters,
                          "ebur128=peak=true:framelog=quiet"]), "-f", "null", "-"],
        capture_output=True, text=True, check=True, timeout=60).stderr
    summary = log[log.rindex("Summary:"):]
    return (float(re.search(r"I:\s+(-?[\d.]+) LUFS", summary)[1]),
            float(re.search(r"Peak:\s+(-?[\d.]+) dBFS", summary)[1]))


@pytest.mark.parametrize("source_db", [-14, 0])
@pytest.mark.parametrize("choice", [value for _label, value in loudness.choices() if value != "off"])
def test_each_loudness_choice_lands_within_one_lu_of_its_target(choice, source_db):
    target = loudness.target_lufs(choice)
    before, _peak = _integrated((), source_db)
    after, peak = _integrated(tuple(loudness.filter_args(choice)), source_db)
    assert abs(before - target) > 1, "the source must start off target, or nothing is proved"
    assert abs(after - target) <= 1, (choice, before, after)
    assert peak <= loudness.TRUE_PEAK_DB + 0.5, (choice, peak)


def test_off_leaves_the_loudness_alone():
    assert loudness.filter_args("off") == []
