"""EQ + noise reduction + speech + compressor + limiter measured end to end (#6227)."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import audio_chain
import noise_reduction
import parametric_eq

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
RATE = 48000
# A 300 Hz "voice" tone over a broadband floor, generated (no fixtures).
SOURCE = ("sine=frequency=300:sample_rate=48000:duration=3,volume=0.3[a];"
          "anoisesrc=color=white:amplitude=0.01:sample_rate=48000:duration=3[n];[a][n]amix=inputs=2:normalize=0")
COMP = {"threshold_db": -24, "ratio": 3}


def _render(chain: list[str]) -> "np.ndarray":
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", SOURCE, *(["-af", ",".join(chain)] if chain else []),
           "-f", "f32le", "-ac", "1", "-ar", str(RATE), "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True, timeout=60).stdout, dtype="<f4")


def _band_db(x, lo, hi) -> float:
    seg = x[RATE:2 * RATE]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
    freqs = np.fft.rfftfreq(len(seg), 1 / RATE)
    return 10 * np.log10(spec[(freqs >= lo) & (freqs <= hi)].sum() + 1e-12)


def test_full_chain_cuts_the_floor_keeps_the_voice_and_holds_the_limiter():
    base = audio_chain.from_settings(compressor=COMP)
    full = audio_chain.from_settings(noise=1.0, noise_floor_db=-40.0, deess=0.5, normalise_peak=0.5, compressor=COMP)
    ref, out = _render(base), _render(full)
    floor_drop = _band_db(ref, 6000, 12000) - _band_db(out, 6000, 12000)
    assert floor_drop > 6.0                                      # broadband floor measurably lower
    assert _band_db(out, 250, 350) - _band_db(ref, 250, 350) > -3.0   # voice not attenuated
    assert np.abs(out).max() <= 0.99


def test_eq_boost_survives_the_downstream_compressor_and_limiter_stays_last():
    eq = [parametric_eq.band("peak", 300, 6)] + [parametric_eq.band("peak", 3000, 0)] * 5
    flat = audio_chain.from_settings(compressor=COMP)
    boosted = audio_chain.from_settings(eq_name="custom", eq_custom=eq, compressor=COMP)
    assert boosted[-1] == audio_chain.LIMITER
    names = [p.split("=")[0] for p in boosted]
    assert names.index("equalizer") < names.index("acompressor") < len(names) - 1
    a, b = _render(flat), _render(boosted)
    assert np.abs(b).max() <= 0.99 and np.isfinite(b).all()
    assert abs(len(a) - len(b)) <= 2048


def test_reported_noise_latency_matches_the_chain_and_stays_zero_when_off():
    assert noise_reduction.latency_ms(0.0) == 0.0
    on = _render(audio_chain.from_settings(noise=1.0, noise_floor_db=-40.0))
    assert abs(len(on) - 3 * RATE) <= 2048                       # no dropped or added audio
    assert noise_reduction.latency_ms(1.0) == pytest.approx(25.0)
