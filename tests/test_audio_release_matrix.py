"""Audio engine release-qualification matrix (#6228): neutral-is-silent, limiter-last and
per-stage measured response on generated signals through real FFmpeg."""
from itertools import combinations
from pathlib import Path
import math
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import audio_chain
import audio_delay
import dialogue_compressor
import equalizer
import night_mode
import parametric_eq
import tone_knobs

np = pytest.importorskip("numpy")
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
RATE = 48000


def _render(source: str, chain: list[str], seconds: float = 2.0) -> "np.ndarray":
    af = ["-af", ",".join(chain)] if chain else []
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-t", str(seconds),
           *af, "-f", "f32le", "-ac", "1", "-ar", str(RATE), "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, dtype="<f4")


def _gain_db(freq: float, chain: list[str], level_db: float = -30.0) -> float:
    """Steady-state gain of a sine at ``freq`` (last second, past filter transients)."""
    amp = 10 ** (level_db / 20) * 8              # lavfi sine peaks at 0.125 (-18 dBFS)
    tone = _render(f"sine=frequency={freq}:sample_rate={RATE}", [f"volume={amp:.6f}"] + chain)[RATE:]
    ref = _render(f"sine=frequency={freq}:sample_rate={RATE}", [f"volume={amp:.6f}"])[RATE:]
    return 20 * math.log10(np.sqrt(np.mean(tone ** 2)) / np.sqrt(np.mean(ref ** 2)))


# ---- neutral is silent -------------------------------------------------------------------
def test_every_neutral_setting_emits_nothing():
    assert parametric_eq.filter_args("flat") == []
    assert parametric_eq.filter_args("speech", bypass=True) == []
    assert tone_knobs.filter_args({"bass": 0, "mid": 0, "treble": 0}) == []
    assert tone_knobs.band_filters(None) == []
    assert equalizer.filter_args("flat") == []
    assert audio_delay.filters(0) == []
    assert night_mode.night_filter("off") == ""
    assert dialogue_compressor.filter_args(None) == []
    assert dialogue_compressor.profile_args("original") == []
    assert audio_chain.from_settings(eq_name="speech", eq_bypass=True) == []


@needs_ffmpeg
def test_neutral_chain_is_bit_identical_to_no_processing():
    chain = audio_chain.from_settings()
    assert chain == []
    assert np.array_equal(_render(f"sine=frequency=440:sample_rate={RATE}", chain), _render(f"sine=frequency=440:sample_rate={RATE}", []))


# ---- limiter always last -----------------------------------------------------------------
def _active_stages():
    custom = [parametric_eq.band("peak", 1000, 6)] + [parametric_eq.band("peak", 3000, 0)] * 5
    return {
        "downmix": dict(downmix="pan=stereo|FL=FL|FR=FR"),
        "delay": dict(delay_filters=audio_delay.filters(120)),
        "night": dict(night=night_mode.night_filter("light")),
        "eq": dict(eq_name="custom", eq_custom=custom),
        "speech": dict(deess=0.5, normalise_peak=0.5),
        "compressor": dict(compressor={"threshold_db": -24, "ratio": 3, "output_gain_db": 3}),
    }


@pytest.mark.parametrize("size", [1, 2, 3, 6])
def test_limiter_is_last_and_unique_for_every_stage_combination(size):
    stages = _active_stages()
    for names in combinations(stages, size):
        kwargs = {}
        for name in names:
            kwargs.update(stages[name])
        chain = audio_chain.from_settings(**kwargs)
        assert chain and chain[-1] == audio_chain.LIMITER, names
        assert chain.count(audio_chain.LIMITER) == 1, names


def test_a_single_active_stage_never_leaves_the_limiter_off():
    for name, kwargs in _active_stages().items():
        chain = audio_chain.from_settings(**kwargs)
        assert chain[-1] == audio_chain.LIMITER, name
        assert audio_chain.from_settings(limiter=False, **kwargs)[-1:] != [audio_chain.LIMITER], name


# ---- per-stage measured response ---------------------------------------------------------
@needs_ffmpeg
def test_parametric_peak_boost_is_measured_relative_to_the_headroom_preamp():
    chain = parametric_eq.filter_args("custom", [parametric_eq.band("peak", 1000, 6, 1.0)]
                                      + [parametric_eq.band("peak", 3000, 0)] * 5)
    at_centre, away = _gain_db(1000, chain), _gain_db(100, chain)
    assert at_centre - away == pytest.approx(6.0, abs=0.7)
    assert away == pytest.approx(-6.0, abs=0.7)            # preamp offsets the boost


@needs_ffmpeg
@pytest.mark.parametrize("kind,freq,probe,expect", [
    ("highpass", 1000, 250, -24.0), ("lowpass", 1000, 4000, -24.0)])
def test_parametric_pass_filters_attenuate_two_octaves_out(kind, freq, probe, expect):
    chain = parametric_eq.filter_args("custom", [parametric_eq.band(kind, freq, 0, 0.707)]
                                      + [parametric_eq.band("peak", 3000, 0)] * 5)
    assert _gain_db(probe, chain) == pytest.approx(expect, abs=4.0)
    assert _gain_db(freq, chain) == pytest.approx(-3.0, abs=1.0)


@needs_ffmpeg
def test_parametric_shelves_move_only_their_own_side():
    low = parametric_eq.filter_args("custom", [parametric_eq.band("lowshelf", 200, 9, 0.707)]
                                    + [parametric_eq.band("peak", 3000, 0)] * 5)
    assert _gain_db(50, low) - _gain_db(5000, low) == pytest.approx(9.0, abs=1.0)
    high = parametric_eq.filter_args("custom", [parametric_eq.band("highshelf", 4000, -9, 0.707)]
                                     + [parametric_eq.band("peak", 3000, 0)] * 5)
    assert _gain_db(10000, high) - _gain_db(100, high) == pytest.approx(-9.0, abs=1.0)


@needs_ffmpeg
def test_bypassed_band_changes_nothing_measurably():
    bands = [parametric_eq.band("peak", 1000, 12, 1.0, on=False)] + [parametric_eq.band("peak", 3000, 0)] * 5
    assert parametric_eq.filter_args("custom", bands) == []


@needs_ffmpeg
def test_tone_knobs_shape_bass_mid_and_treble_where_labelled():
    bass = tone_knobs.band_filters({"bass": 9})
    assert _gain_db(40, bass) - _gain_db(2000, bass) == pytest.approx(9.0, abs=1.5)
    mid = tone_knobs.band_filters({"mid": -9})
    assert _gain_db(1000, mid) - _gain_db(100, mid) == pytest.approx(-9.0, abs=1.5)
    treble = tone_knobs.band_filters({"treble": 9})
    assert _gain_db(16000, treble) - _gain_db(500, treble) == pytest.approx(9.0, abs=1.5)


@needs_ffmpeg
@pytest.mark.parametrize("input_db", [-50.0, -30.0, -20.0, -10.0])
def test_compressor_static_response_matches_the_documented_transfer_curve(input_db):
    settings = {"threshold_db": -30, "ratio": 4, "attack_ms": 1, "release_ms": 50, "makeup_db": 0}
    chain = dialogue_compressor.filter_args(settings, limiter=False)
    measured = _gain_db(1000, chain, level_db=input_db)
    assert measured == pytest.approx(dialogue_compressor.static_gain_db(settings, input_db), abs=1.5)


@needs_ffmpeg
def test_delay_shifts_an_impulse_by_the_requested_milliseconds_and_negative_trims():
    def first_peak(ms):
        pulse = _render(f"aevalsrc='if(eq(n,24000),1,0)':s={RATE}", audio_delay.filters(ms), 2.0)
        return int(np.argmax(np.abs(pulse)))
    base = first_peak(0)
    assert first_peak(250) - base == pytest.approx(0.250 * RATE, abs=64)
    assert base - first_peak(-250) == pytest.approx(0.250 * RATE, abs=64)


@needs_ffmpeg
@pytest.mark.parametrize("boost", [12, 24])
def test_limiter_ceiling_holds_for_hot_input_with_every_stage_on(boost):
    stages = _active_stages()
    kwargs = {}
    for part in ("eq", "speech", "compressor"):
        kwargs.update(stages[part])
    chain = audio_chain.from_settings(**kwargs)
    peak = float(np.max(np.abs(_render(f"sine=frequency=300:sample_rate={RATE}", [f"volume={boost}dB"] + chain))))
    assert peak <= 0.95


@needs_ffmpeg
def test_silence_stays_silent_through_the_full_chain():
    kwargs = {}
    for part in _active_stages().values():
        kwargs.update(part)
    kwargs["downmix"] = None                       # mono probe: stereo pan has no source channels
    out = _render(f"anullsrc=r={RATE}", audio_chain.from_settings(**kwargs))
    assert float(np.max(np.abs(out))) < 1e-3
