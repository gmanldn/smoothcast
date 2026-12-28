"""Lookahead limiter compensation: version gating, sample alignment and EOF flush (#6228)."""
from __future__ import annotations

import math
import shutil
import struct
import subprocess

import pytest

import ffmpeg_compat
import dialogue_compressor
import streamer


@pytest.mark.parametrize("version,enabled", [(None, False), ((5, 0), False), ((5, 1), True), ((7, 1), True)])
def test_limiter_latency_uses_verified_version_and_preserves_filter_order(version, enabled):
    chain = ["volume=3dB", dialogue_compressor.LIMITER, "atempo=1.2", streamer._LIMITER]
    got = ffmpeg_compat.compensate_limiter_latency(chain, version)
    expected = [part + ":latency=1" if enabled and part.startswith("alimiter=") else part for part in chain]
    assert got == expected
    assert ffmpeg_compat.compensate_limiter_latency(got, version) == got
    assert chain[1] == dialogue_compressor.LIMITER
    assert got is not chain


def test_limiter_latency_preserves_explicit_option_and_neutral_chain():
    chain = ["alimiter=limit=0.89:latency=0", "loudnorm=I=-16"]
    assert ffmpeg_compat.compensate_limiter_latency(chain, (7, 1)) == chain
    assert ffmpeg_compat.compensate_limiter_latency([], (7, 1)) == []


@pytest.fixture(scope="module")
def supported_ffmpeg():
    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("ffmpeg unavailable")
    from ffmpeg_version import parse_version
    result = subprocess.run([binary, "-version"], capture_output=True, text=True, check=True, timeout=10)
    version = parse_version(result.stdout)
    if version is None or version < (5, 1):
        pytest.skip("native latency compensation needs FFmpeg 5.1+")
    return binary, version


@pytest.mark.parametrize("rate", [16000, 44100, 48000, 96000])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("limiter", [dialogue_compressor.LIMITER, streamer._LIMITER])
def test_limiter_preserves_impulse_position_tail_and_stereo_alignment(supported_ffmpeg, rate, channels, limiter):
    binary, version = supported_ffmpeg
    count = rate // 2
    at = count // 2
    samples = [0.0] * count
    samples[at], samples[-1] = 0.5, 0.25
    interleaved = [v for a in samples for v in ((a,) if channels == 1 else (a, -a / 2))]
    data = struct.pack(f"<{len(interleaved)}f", *interleaved)

    def render(chain):
        out = subprocess.run([binary, "-v", "error", "-f", "f32le", "-ar", str(rate),
                              "-ac", str(channels), "-i", "-", "-af", ",".join(chain),
                              "-f", "f32le", "-"], input=data, capture_output=True,
                             check=True, timeout=10).stdout
        return struct.unpack(f"<{len(out) // 4}f", out)

    old = render([limiter])
    new = render(ffmpeg_compat.compensate_limiter_latency([limiter], version))
    assert len(old) == len(new) == len(interleaved)
    # Mutation control: same duration does not prove sync. The old path loses the tail.
    assert max(range(count), key=lambda i: abs(old[i * channels])) - at == int(rate * .005) - 1
    assert max(range(count), key=lambda i: abs(new[i * channels])) == at
    assert abs(old[-channels]) < 1e-8 and abs(new[-channels]) > 0.24
    if channels == 2:
        assert abs(new[-1] + new[-2] / 2) < 1e-6


@pytest.mark.parametrize("compensated", [False, True])
def test_output_limiter_keeps_full_scale_tone_below_minus_one_dbfs(supported_ffmpeg, compensated):
    binary, version = supported_ffmpeg
    rate = 48000
    tone = [math.sin(2 * math.pi * 997 * i / rate) for i in range(rate * 2)]
    chain = [streamer._LIMITER]
    if compensated:
        chain = ffmpeg_compat.compensate_limiter_latency(chain, version)
    out = subprocess.run([binary, "-v", "error", "-f", "f32le", "-ar", str(rate), "-ac", "1",
                          "-i", "-", "-af", ",".join(chain), "-f", "f32le", "-"],
                         input=struct.pack(f"<{len(tone)}f", *tone), capture_output=True,
                         check=True, timeout=10).stdout
    peak = max(abs(v) for v in struct.unpack(f"<{len(out) // 4}f", out))
    assert peak <= 10 ** (-1 / 20), f"peak {20 * math.log10(peak):.3f} dBFS"
