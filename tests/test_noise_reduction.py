"""Noise reduction stage (#6227), measured on real FFmpeg output."""
from __future__ import annotations

import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import audio_chain
import noise_reduction as nr

RATE = 48000


def test_neutral_clamped_and_chained_before_speech_stages():
    assert nr.filter_args(0) == [] and nr.filter_args("x") == [] and nr.latency_ms(0) == 0.0
    assert nr.filter_args(5) == ["afftdn=nr=24.0:nf=-45"]
    assert audio_chain.from_settings() == []
    chain = audio_chain.from_settings(noise=0.5, deess=0.5, normalise_peak=0.5)
    assert [c.split("=")[0] for c in chain] == ["afftdn", "asoftclip", "deesser", "speechnorm", "alimiter"]


def _noise_then_tone(filters):
    src = "aevalsrc='0.05*random(0)*2-0.05+if(gte(t,1),0.3*sin(2*PI*440*t),0)':s=48000:d=2"
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", src]
    cmd += (["-af", ",".join(filters)] if filters else []) + ["-f", "s16le", "-ac", "1", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True, timeout=60).stdout
    return struct.unpack(f"<{len(data) // 2}h", data)


def _db(values):
    return 20 * math.log10(max(1e-9, math.sqrt(sum(v * v for v in values) / len(values)) / 32768.0))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_floor_drops_signal_kept_and_latency_matches_report():
    raw, clean = _noise_then_tone([]), _noise_then_tone(nr.filter_args(0.5, -30))
    assert len(clean) == len(raw)
    floor, tone = slice(RATE // 4, RATE // 2), slice(RATE + RATE // 4, RATE + RATE // 2)
    assert _db(raw[floor]) - _db(clean[floor]) > 8.0
    assert abs(_db(raw[tone]) - _db(clean[tone])) < 1.0
    onset = next(i for i in range(RATE, len(clean)) if abs(clean[i]) > 0.1 * 32768) - RATE
    assert abs(onset * 1000 / RATE - nr.latency_ms(0.5)) < 5.0
