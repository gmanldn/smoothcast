"""De-esser and speech normaliser (#6227), measured on real FFmpeg decoded output."""
from __future__ import annotations

import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import speech_enhance as se

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
RATE = 48000


def test_zero_and_invalid_settings_emit_nothing():
    assert se.filter_args() == []
    assert se.filter_args("x", None) == []
    assert se.filter_args(float("nan"), float("inf")) == []


def test_order_and_clamping():
    chain = se.filter_args(5, 0.9, 99)
    assert chain[:2] == ["asoftclip=type=hard", "deesser=i=1.00:m=0.5:f=0.5"] and chain[2].startswith("speechnorm=p=0.90:e=")
    assert float(chain[2].split(":e=")[1].split(":")[0]) <= 50.0


def _rms_db(filters, freq, peak):
    # lavfi sine peaks at 0.125, so scale by 8 to make ``peak`` the true amplitude.
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
           f"sine=frequency={freq}:sample_rate={RATE}:duration=2",
           "-af", ",".join([f"volume={peak * 8}"] + filters), "-f", "s16le", "-ac", "1", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True, timeout=60).stdout
    values = struct.unpack(f"<{len(data) // 2}h", data)[RATE:]
    return 20 * math.log10(math.sqrt(sum(v * v for v in values) / len(values)) / 32768.0)


@needs_ffmpeg
def test_deesser_cuts_sibilance_but_leaves_voiced_band():
    ess = _rms_db([], 7000, 0.5) - _rms_db(se.deesser_args(1.0), 7000, 0.5)
    voiced = _rms_db([], 300, 0.5) - _rms_db(se.deesser_args(1.0), 300, 0.5)
    assert ess > 3.0 and abs(voiced) < 0.5


@needs_ffmpeg
def test_speechnorm_lifts_quiet_speech_within_the_gain_bound():
    quiet = _rms_db([], 300, 0.02)
    lifted = _rms_db(se.speechnorm_args(0.5, 12.0), 300, 0.02)
    assert 3.0 < lifted - quiet <= 13.0
    loud = _rms_db([], 300, 0.5)
    assert _rms_db(se.speechnorm_args(0.5, 12.0), 300, 0.5) - loud < 1.0
