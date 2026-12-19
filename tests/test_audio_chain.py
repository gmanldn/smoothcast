"""Audio stage ordering (#6227): downmix, delay, night, EQ, compressor, then the limiter last."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import audio_chain
import audio_delay
import dialogue_compressor
import night_mode
import parametric_eq


def test_neutral_settings_emit_no_filter_at_all():
    assert audio_chain.compose() == []
    assert audio_chain.from_settings() == []
    assert audio_chain.from_settings(delay_filters=audio_delay.filters(0)) == []


def test_every_stage_appears_in_the_documented_order_with_the_limiter_last():
    custom = [parametric_eq.band("peak", 1000, 6)] + [parametric_eq.band("peak", 3000, 0)] * 5
    chain = audio_chain.from_settings(
        downmix="pan=stereo|FL=FL|FR=FR", delay_filters=audio_delay.filters(200),
        night=night_mode.night_filter("light"), eq_name="custom", eq_custom=custom,
        compressor={"threshold_db": -24, "ratio": 3})
    assert chain[-1] == audio_chain.LIMITER and chain.count(audio_chain.LIMITER) == 1
    kinds = [part.split("=")[0] for part in chain]
    assert kinds[0] == "pan"
    delay_at = next(i for i, p in enumerate(chain) if "adelay" in p or "atrim" in p or "asetpts" in p)
    night_at = next(i for i, p in enumerate(chain) if p.startswith("acompressor=") and "makeup=" in p)
    eq_at = kinds.index("volume")                      # EQ headroom preamp opens the EQ stage
    comp_at = len(chain) - 1 - kinds[::-1].index("acompressor")
    assert 0 < delay_at < night_at < eq_at < comp_at < len(chain) - 1


def test_limiter_is_dropped_when_not_requested_or_when_nothing_is_active():
    assert audio_chain.compose(limiter=False, night="x") == ["x"]
    assert audio_chain.compose(limiter=True) == []
    chain = audio_chain.from_settings(compressor={"threshold_db": -24, "ratio": 3}, limiter=False)
    assert dialogue_compressor.LIMITER not in chain


def test_speech_stage_sits_between_eq_and_compressor_and_is_neutral_by_default():
    assert audio_chain.from_settings(deess=0, normalise_peak=0) == []
    comp = {"threshold_db": -24, "ratio": 3}
    chain = audio_chain.from_settings(deess=0.6, normalise_peak=0.5, compressor=comp)
    kinds = [part.split("=")[0] for part in chain]
    assert kinds.index("deesser") < kinds.index("speechnorm") < kinds.index("acompressor")
    assert chain[-1] == audio_chain.LIMITER
    eq = audio_chain.from_settings(eq_name="custom", deess=0.6,
                                   eq_custom=[parametric_eq.band("peak", 1000, 6)] + [parametric_eq.band("peak", 3000, 0)] * 5)
    assert [p.split("=")[0] for p in eq].index("volume") < [p.split("=")[0] for p in eq].index("deesser")


def test_full_chain_runs_in_real_ffmpeg_keeps_length_and_bounds_peak():
    import shutil
    import struct
    import subprocess
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    chain = audio_chain.from_settings(deess=0.8, normalise_peak=0.9, max_gain_db=24,
                                      compressor={"threshold_db": -24, "ratio": 3})
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=2",
           "-af", ",".join(["volume=8"] + chain), "-f", "s16le", "-ac", "1", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True).stdout
    samples = struct.unpack(f"<{len(data) // 2}h", data)
    assert abs(len(samples) - 96000) <= 1024              # no dropped or added audio
    assert max(abs(v) for v in samples) / 32768.0 <= 0.99  # limiter holds the ceiling


# ---- measured limiter ceiling with gain stages ahead of and behind it (#6228) -------------
CEILING = 0.89   # alimiter limit in audio_chain.LIMITER


def _peak(chain, boost_db):
    import shutil
    import subprocess
    import pytest
    np = pytest.importorskip("numpy")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=3",
           "-af", ",".join([f"volume={boost_db}dB"] + chain), "-f", "f32le", "-ac", "1", "-ar", "48000", "-"]
    out = np.frombuffer(subprocess.run(cmd, capture_output=True, check=True, timeout=60).stdout, dtype="<f4")
    return float(np.max(np.abs(out[24000:])))          # past any look-ahead / loudnorm warm-up


def _hot_settings():
    boost = [parametric_eq.band("peak", 300, 9, 1.0)] + [parametric_eq.band("peak", 3000, 0)] * 5
    return dict(eq_name="custom", eq_custom=boost, deess=0.5, normalise_peak=0.0,
                compressor={"threshold_db": -30, "ratio": 2, "makeup_db": 12})


def test_limiter_ceiling_holds_with_every_gain_stage_ahead_of_it():
    chain = audio_chain.from_settings(**_hot_settings())
    assert chain[-1] == audio_chain.LIMITER
    for boost in (24, 30):
        peak = _peak(chain, boost)
        assert peak <= CEILING * 1.02, (boost, peak)
    assert _peak(chain, 24) >= CEILING * 0.98, "the limiter should be doing real work, not idle"
    # control: the same gain placed after the limiter must break the ceiling, so this test can fail
    assert _peak(chain + ["volume=6dB"], 24) > CEILING * 1.5


def test_loudness_target_after_the_limiter_cannot_raise_the_peak_over_the_ceiling():
    import streamer
    chain = streamer.audio_filters("dialogue", 6.0, "programme", compressor=_hot_settings()["compressor"])
    assert chain[-2] == audio_chain.LIMITER and chain[-1].startswith("loudnorm=")
    assert _peak(chain, 24) <= CEILING * 1.02


# ---- bounded run: the speech stage must not stall ffmpeg at realistic gain (#6228) ----------
def test_speech_chain_finishes_in_bounded_time_with_finite_output_at_realistic_gain():
    """Hot sine through de-esser + speechnorm + compressor + limiter.

    Investigation (#6228): feeding ``deesser`` a signal ~+24 dB over full scale makes it emit
    NaN/inf, and ``speechnorm`` after it then never finishes (ffmpeg 7.1).  Up to +18 dB of
    pre-gain (far beyond what the downmix/night/EQ stages add; EQ headroom is applied first)
    the chain is finite and fast, which is what this guards with a hard timeout.
    """
    import shutil
    import subprocess
    import pytest
    np = pytest.importorskip("numpy")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    chain = audio_chain.from_settings(deess=0.5, normalise_peak=0.9, max_gain_db=24,
                                      compressor={"threshold_db": -30, "ratio": 2, "makeup_db": 12})
    assert any(f.startswith("speechnorm") for f in chain) and any(f.startswith("deesser") for f in chain)
    for boost in (0, 12, 18):
        cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=3",
               "-af", ",".join([f"volume={boost}dB"] + chain), "-f", "f32le", "-ac", "1", "-"]
        out = np.frombuffer(subprocess.run(cmd, capture_output=True, check=True, timeout=30).stdout, dtype="<f4")
        assert len(out) >= 3 * 48000 - 2048, (boost, len(out))
        assert np.isfinite(out).all(), boost
        assert float(np.max(np.abs(out[24000:]))) <= CEILING * 1.02, boost


def test_noise_latency_is_compensated_in_the_lip_sync_delay():
    import noise_reduction
    lat = int(noise_reduction.LATENCY_MS)
    assert audio_chain.from_settings(delay_ms=0) == []
    assert audio_chain.from_settings(delay_ms=200) == audio_chain.from_settings(delay_filters=audio_delay.filters(200))
    on = audio_chain.from_settings(delay_ms=200, noise=0.5)
    assert on[0] == audio_delay.filters(200 - lat)[0]
    assert audio_chain.from_settings(delay_ms=0, noise=0.5)[:2] == audio_delay.filters(-lat)
    assert not any("atrim" in p for p in audio_chain.from_settings(delay_ms=0, noise=0.01))
