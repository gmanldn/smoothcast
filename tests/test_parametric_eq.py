"""Parametric EQ model (#6224): validation plus frequency response measured on real FFmpeg output."""
from __future__ import annotations

import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import parametric_eq as eq

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
RATE = 48000


@pytest.fixture(autouse=True)
def _full_headroom(monkeypatch):
    """This file checks the peak-bound maths, so the preamp offsets the whole boost here.

    The shipped drive (boost let through into the limiter) is covered in test_live_meter_motion.py.
    """
    monkeypatch.setattr(eq, "DRIVE_DB", 0.0)


def test_flat_bypass_and_zero_gain_emit_no_filter():
    assert eq.filter_args() == []
    assert eq.filter_args("speech", bypass=True) == []
    zero = [eq.band("peak", 1000, 0)] * 6
    assert eq.filter_args("custom", zero) == []


def test_invalid_input_is_clamped_or_flat():
    assert eq.clamp("junk") == eq.clamp(None) == eq.PRESETS["flat"][1]
    assert eq.clamp([eq.band()] * 3) == eq.PRESETS["flat"][1]  # fewer than six bands
    wild = [{"type": "nope", "freq": 1e9, "gain": "x", "q": -4}, {"type": "peak", "freq": float("nan"),
            "gain": 99, "q": 99}] + [eq.band()] * 4
    for b in eq.clamp(wild):
        assert b["type"] in eq.TYPES and eq.FREQ_MIN <= b["freq"] <= eq.FREQ_MAX
        assert abs(b["gain"]) <= eq.GAIN_MAX_DB and eq.Q_MIN <= b["q"] <= eq.Q_MAX


def test_presets_have_at_least_six_bands_and_each_type_builds_its_filter():
    for _name, bands in eq.PRESETS.values():
        assert eq.MIN_BANDS <= len(bands) <= eq.MAX_BANDS
    custom = [eq.band("highpass", 100), eq.band("lowpass", 8000), eq.band("lowshelf", 150, 4),
              eq.band("highshelf", 6000, -3), eq.band("peak", 1000, 6, 2), eq.band("peak", 3000, 0, 1, on=False)]
    prefix, *args = eq.filter_args("custom", custom)
    assert prefix == eq.HEADROOM_FORMAT
    assert args[0] == "volume=-6.0dB" and eq.headroom_db("custom", custom) == -6.0
    assert args[1:3] == ["highpass=f=100.0:p=1", "highpass=f=100.0:t=q:w=1.000"]
    assert args[3:5] == ["lowpass=f=8000.0:p=1", "lowpass=f=8000.0:t=q:w=1.000"]
    kinds = [a.split("=")[0] for a in args[5:]]
    assert kinds == ["lowshelf", "highshelf", "equalizer"]
    assert eq.filter_args("custom", [dict(b, on=False) for b in custom]) == []


def _gain_db(filters, freq):
    """Measured steady-state gain of the chain at ``freq`` (output RMS over input RMS)."""
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
           f"sine=frequency={freq}:sample_rate={RATE}:duration=1.0", "-af", ",".join(filters or ["anull"]),
           "-f", "s16le", "-ac", "1", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True).stdout
    values = struct.unpack(f"<{len(data) // 2}h", data)[RATE // 2:]
    rms = math.sqrt(sum(v * v for v in values) / len(values))
    return 20 * math.log10(rms / (0.125 * 32768 / math.sqrt(2)))


@needs_ffmpeg
def test_bell_boost_peaks_at_its_centre_with_the_requested_gain():
    bands = [eq.band("peak", 1000, 9, 2)] + [eq.band("peak", 1000, 0)] * 5
    args = eq.filter_args("custom", bands)
    # volume preamp (-9 dB) offsets the +9 dB boost: centre ends near 0 dB, far bins at -9.
    centre, far = _gain_db(args, 1000), _gain_db(args, 100)
    assert abs((centre - far) - 9.0) < 0.7
    assert centre > _gain_db(args, 2000) + 3


@needs_ffmpeg
def test_shelves_and_filters_shape_the_response_on_the_right_side():
    cases = {
        "lowshelf": ([eq.band("lowshelf", 200, 8, 0.707)], 50, 4000, True),
        "highshelf": ([eq.band("highshelf", 4000, -8, 0.707)], 12000, 200, False),
    }
    pad = [eq.band("peak", 1000, 0)] * 5
    for kind, (band, probe, ref, boost) in cases.items():
        args = eq.filter_args("custom", band + pad)
        delta = _gain_db(args, probe) - _gain_db(args, ref)
        assert (delta > 5) if boost else (delta < -5), kind
    hp = eq.filter_args("custom", [eq.band("highpass", 1000, 0, 0.707)] + pad)
    assert _gain_db(hp, 100) < _gain_db(hp, 8000) - 15
    lp = eq.filter_args("custom", [eq.band("lowpass", 1000, 0, 0.707)] + pad)
    assert _gain_db(lp, 8000) < _gain_db(lp, 100) - 15


@needs_ffmpeg
def test_speech_preset_lifts_presence_over_low_mud_and_headroom_keeps_peak_gain_near_unity():
    args = eq.filter_args("speech")
    assert _gain_db(args, 2500) > _gain_db(args, 250) + 3
    assert max(_gain_db(args, f) for f in (200, 1000, 2500, 4500, 8000)) <= 1.0  # overlapping bells may add ~0.7 dB


SWEEP = (31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)


def test_response_is_exactly_flat_when_neutral_or_bypassed():
    assert eq.response_db(SWEEP) == [0.0] * len(SWEEP)
    assert eq.response_db(SWEEP, "speech", bypass=True) == [0.0] * len(SWEEP)
    assert eq.headroom_db("speech", bypass=True) == 0.0 and eq.headroom_db() == 0.0


def test_response_includes_headroom_and_is_bounded_by_it():
    bands = [eq.band("peak", 1000, 9, 2)] + [eq.band("peak", 1000, 0)] * 5
    assert eq.headroom_db("custom", bands) == -9.0
    curve = eq.response_db([1000, 50], "custom", bands)
    assert abs(curve[0] - 0.0) < 0.1 and abs(curve[1] + 9.0) < 0.2


@needs_ffmpeg
@pytest.mark.parametrize("name", ["speech", "warm_vocal"])
def test_modelled_response_matches_ffmpeg_measured_sweep(name):
    args = eq.filter_args(name)
    modelled = eq.response_db(SWEEP, name)
    for freq, expect in zip(SWEEP, modelled):
        assert abs(_gain_db(args, freq) - expect) < 0.5, (name, freq)


@needs_ffmpeg
def test_modelled_response_matches_ffmpeg_for_every_band_type():
    bands = [eq.band("highpass", 120, 0, 0.9), eq.band("lowpass", 9000, 0, 0.8),
             eq.band("lowshelf", 200, 6, 0.707), eq.band("highshelf", 5000, -5, 0.707),
             eq.band("peak", 1500, 7, 2.5), eq.band("peak", 700, -6, 0.6)]
    args = eq.filter_args("custom", bands)
    for freq, expect in zip(SWEEP, eq.response_db(SWEEP, "custom", bands)):
        assert abs(_gain_db(args, freq) - expect) < 0.5, freq


@pytest.mark.parametrize("kind", ["highpass", "lowpass"])
def test_pass_filters_have_18_db_octave_slope_and_minus_three_db_corner(kind):
    band = eq.band(kind, 1000)
    args = eq.filter_args("custom", [band] + [eq.band()] * 5)
    assert args == [eq.HEADROOM_FORMAT, f"{kind}=f=1000.0:p=1", f"{kind}=f=1000.0:t=q:w=1.000"]
    corner = _gain_db(args, 1000)
    one_octave = _gain_db(args, 500 if kind == "highpass" else 2000)
    assert abs(corner + 3.0) < 0.7
    assert one_octave < -18


def test_pass_editor_exposes_the_fixed_slope_without_replacing_saved_q():
    import portal_audio_panel as audio

    html = audio.panel_html()
    assert 'id="audioEqBand0-q-label"' in html
    assert 'text(get("audioEqBand"+i+"-q-label"),pass?"dB/oct":"Q")' in audio.SCRIPT
    assert 'f==="q"&&pass?18:b[at+1]' in audio.SCRIPT
    assert 'EQ_FIELDS[at]==="q"&&/pass$/.test(kind))continue' in audio.SCRIPT


@needs_ffmpeg
def test_each_band_type_measurably_shapes_the_signal_where_it_claims_to():
    """Independent of the response model: real FFmpeg gain at a probe frequency per band type."""
    def measured(bands, freq):
        args = eq.filter_args("custom", bands)
        return _gain_db(args, freq) - eq.headroom_db("custom", bands)   # isolate the band from headroom
    flat = [eq.band("peak", 3000, 0)] * 5
    cases = [
        (eq.band("highpass", 200), 40, lambda g: g < -12),
        (eq.band("highpass", 200), 4000, lambda g: abs(g) < 0.5),
        (eq.band("lowpass", 6000), 16000, lambda g: g < -12),
        (eq.band("lowpass", 6000), 300, lambda g: abs(g) < 0.5),
        (eq.band("lowshelf", 150, 6), 40, lambda g: 5 < g < 7),
        (eq.band("lowshelf", 150, 6), 4000, lambda g: abs(g) < 0.5),
        (eq.band("highshelf", 6000, -6), 16000, lambda g: -7 < g < -5),
        (eq.band("peak", 1000, 6, 2), 1000, lambda g: 5.5 < g < 6.5),
        (eq.band("peak", 1000, 6, 2), 8000, lambda g: abs(g) < 0.5),
    ]
    for band, freq, ok in cases:
        gain = measured([band] + flat, freq)
        assert ok(gain), (band["type"], freq, gain)
    # control: a disabled band measures flat, so the assertions above can fail
    off = dict(eq.band("highpass", 200), on=False)
    assert abs(measured([off] + flat, 40)) < 0.5


def test_every_preset_is_valid_and_neutral_ones_emit_nothing():
    for name, (_label, bands) in eq.PRESETS.items():
        assert eq.clamp(bands) == [eq.clamp_band(b) for b in bands]
        assert eq.MIN_BANDS <= len(bands) <= eq.MAX_BANDS
    assert eq.filter_args("flat") == []
    for name in eq.ORDER[1:]:
        assert eq.filter_args(name), name


def test_step_preset_wraps_both_ways_and_recovers_from_custom():
    assert eq.step_preset("flat", 1) == eq.ORDER[1]
    assert eq.step_preset("flat", -1) == eq.ORDER[-1]
    assert eq.step_preset(eq.ORDER[-1], 1) == "flat"
    assert eq.step_preset("custom", 1) == eq.ORDER[1]
    assert eq.step_preset(None, -1) == eq.ORDER[-1]
    seen, cur = [], "flat"
    for _ in eq.ORDER:
        cur = eq.step_preset(cur)
        seen.append(cur)
    assert sorted(seen) == sorted(eq.ORDER)


@pytest.mark.parametrize("off", [False, 0, 0.0, None, "false", "off"])
def test_a_band_stored_as_off_in_any_common_encoding_stays_off(off):
    # Persisted JSON/settings may carry 0 or "false"; only a missing flag means on.
    loud = dict(eq.band("peak", 1000, 9), on=off)
    assert eq.clamp_band(loud)["on"] is False
    assert eq.filter_args("custom", [loud] + [eq.band("peak", 300, 0)] * 5) == []


@pytest.mark.parametrize("on", [True, 1, "true", "on"])
def test_a_band_flagged_on_or_without_a_flag_stays_on(on):
    assert eq.clamp_band({"type": "peak", "gain": 9, "on": on})["on"] is True
    assert eq.clamp_band({"type": "peak", "gain": 9})["on"] is True


def _dense_peak_db(bands, rate=48000):
    """Highest modelled response of the whole emitted chain, preamp included, on a dense grid."""
    freqs = [20.0 * (1000.0 ** (i / 1999)) for i in range(2000)] + [b["freq"] for b in bands]
    return max(eq.response_db(freqs, "custom", bands, rate=rate))


STACKED_CURVES = {
    "identical bells": [eq.band("peak", 1000, 6, 1.0)] * 2 + [eq.band("peak", 1000, 0)] * 4,
    "triple stack": [eq.band("peak", 1000, 6, 1.0)] * 3 + [eq.band("peak", 1000, 0)] * 3,
    "overlapping shelf and bell": [eq.band("lowshelf", 200, 8, 0.707), eq.band("peak", 200, 8, 1.0)]
                                  + [eq.band("peak", 1000, 0)] * 4,
    "overlapping high shelves": [eq.band("highshelf", 4000, 6, 0.707), eq.band("highshelf", 6000, 6, 0.707)]
                                + [eq.band("peak", 1000, 0)] * 4,
    "high-Q shelf overshoot": [eq.band("lowshelf", 300, 12, 10.0)] + [eq.band("peak", 1000, 0)] * 5,
    "boost under a cut": [eq.band("peak", 1000, 10, 2.0), eq.band("peak", 1000, -4, 2.0)]
                         + [eq.band("peak", 1000, 0)] * 4,
}


@pytest.mark.parametrize("name", sorted(STACKED_CURVES))
def test_overlapping_boosts_never_exceed_unity_after_the_preamp(name):
    bands = STACKED_CURVES[name]
    assert _dense_peak_db(bands) <= 0.1, (name, _dense_peak_db(bands))
    assert eq.headroom_db("custom", bands) <= -max(b["gain"] for b in bands) + 1e-9
    if not any(b["gain"] < 0 for b in bands):  # a cut may legitimately leave the single-boost offset
        assert _dense_peak_db(bands) >= -0.3, "the bound must not attenuate far past what is needed"


@pytest.mark.parametrize("rate", [8000, 44100, 96000])
def test_headroom_bound_holds_when_the_chain_is_evaluated_at_other_sample_rates(rate):
    bands = STACKED_CURVES["overlapping shelf and bell"]
    assert _dense_peak_db(bands, rate) <= 0.5


def test_disjoint_boosts_keep_the_single_largest_boost_preamp():
    bands = [eq.band("peak", 100, 6, 8.0), eq.band("peak", 8000, 6, 8.0)] + [eq.band("peak", 1000, 0)] * 4
    assert eq.headroom_db("custom", bands) == -6.0
    assert eq.filter_args("custom", bands)[1] == "volume=-6.0dB"


def test_headroom_calculation_is_bounded_and_shared_by_display_and_encoder():
    import time
    bands = [eq.band("peak", 1000 + i, 15, 10.0) for i in range(10)]
    start = time.perf_counter()
    for _ in range(20):
        eq.filter_args("custom", bands)
    assert time.perf_counter() - start < 2.0
    shown = eq.headroom_db("custom", bands)
    assert eq.filter_args("custom", bands)[1] == f"volume={shown:.1f}dB"
    assert eq.response_db([1000], "custom", bands)[0] <= 0.1


def test_audio_panel_plots_real_preset_response_and_host_controls():
    import parametric_eq
    import portal_audio_panel
    import settings_catalog
    html = portal_audio_panel.panel_html()
    assert 'id="audioEqPlot"' in html and 'id="audioSetting-eq_preset"' in html
    assert 'id="audioSetting-eq_bypass"' in html
    for name in parametric_eq.PRESETS:
        assert f'data-eq-preset="{name}"' in html
    paths = portal_audio_panel._eq_paths()
    assert paths["flat"].count(" 60.0") == 96  # flat is exactly 0 dB everywhere
    assert paths["warm_vocal"] != paths["flat"]  # the plot changes with the real response
    values = settings_catalog.host_setting_values({"eq_preset": "speech", "eq_bypass": True})
    assert values["eq_preset"] == "speech" and values["eq_bypass"] is True
    assert settings_catalog.host_setting_values({"eq_preset": "evil"})["eq_preset"] == "flat"

# --- #6427 acceptance: regression, edge inputs, measured FFmpeg behaviour ------------------

def _largest_boost_only(bands):
    return -max([0.0] + [b["gain"] for b in eq.clamp(bands) if b["on"] and b["type"] in ("peak", "lowshelf", "highshelf")])


def test_old_largest_boost_assumption_is_provably_insufficient_for_stacked_bells():
    bands = STACKED_CURVES["triple stack"]
    old = _largest_boost_only(bands)
    assert old == -6.0
    assert eq.headroom_db("custom", bands) < old - 5.0   # three coincident +6 dB bells need ~ -18 dB
    assert _dense_peak_db(bands) <= 0.1
    assert _dense_peak_db(bands) - (eq.headroom_db("custom", bands) - old) > 3  # old preamp left > +3 dB


def test_disabled_zero_and_malformed_bands_add_no_attenuation():
    junk = [eq.band("peak", 1000, 6, 2), dict(eq.band("peak", 1000, 12, 2), on=False),
            eq.band("peak", 1000, 0, 2), {"type": "peak", "freq": "x", "gain": None, "q": float("nan")},
            {"gain": float("inf")}, None, "bad"]
    assert eq.headroom_db("custom", junk) <= 0.0
    assert eq.filter_args("custom", junk)[1].startswith("volume=-")
    assert eq.headroom_db("custom", [eq.band("peak", 1000, 6, 2)] + [eq.band("peak", 1000, 0)] * 5) == -6.0
    assert eq.headroom_db("custom", junk[:1] + junk[1:3] * 2 + [eq.band("peak", 1000, 0)] * 2) == -6.0


@pytest.mark.parametrize("count", [6, 7, 8, 9, 10])
def test_arbitrary_band_counts_stay_under_unity_and_are_deterministic(count):
    kinds = ["peak", "lowshelf", "highshelf", "peak"]
    bands = [eq.band(kinds[i % 4], 80 * (1.9 ** i), 3 + i % 5, 0.5 + i % 4) for i in range(count)]
    first = eq.headroom_db("custom", bands)
    assert first == eq.headroom_db("custom", bands)
    assert _dense_peak_db(bands) <= 0.15
    assert eq.filter_args("custom", bands) == eq.filter_args("custom", list(bands))


@pytest.mark.parametrize("rate", [8000, 11025, 22050, 44100, 48000, 88200, 96000, 192000])
def test_nyquist_edge_rates_produce_finite_bounded_headroom(rate):
    bands = [eq.band("highshelf", 20000, 12, 4.0), eq.band("peak", 19000, 9, 8.0)] + [eq.band("peak", 1000, 0)] * 4
    curve = eq.response_db([100, 1000, 10000, 20000, rate / 2 - 1], "custom", bands, rate=rate)
    assert all(math.isfinite(v) for v in curve)
    assert math.isfinite(eq.headroom_db("custom", bands))


def test_headroom_cost_is_a_fixed_budget_independent_of_gain_and_q():
    import time
    heavy = [eq.band("peak", 50 * (1.5 ** i), 15, 20.0) for i in range(10)]
    start = time.perf_counter()
    for _ in range(10):
        eq.headroom_db("custom", heavy)
    per_call = (time.perf_counter() - start) / 10
    assert per_call < 0.25, per_call   # 10 bands x (96 + centres + 48) evaluations; generous CI budget


def _ffmpeg_f32(filters, samples, channels=1):
    data = struct.pack(f"<{len(samples)}f", *samples)
    cmd = ["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(RATE), "-ac", str(channels), "-i", "-",
           "-af", ",".join(filters or ["anull"]), "-f", "f32le", "-"]
    out = subprocess.run(cmd, input=data, capture_output=True, check=True).stdout
    return struct.unpack(f"<{len(out) // 4}f", out)


@needs_ffmpeg
@pytest.mark.parametrize("name", ["triple stack", "overlapping shelf and bell", "high-Q shelf overshoot"])
def test_measured_tone_sweep_of_stacked_curves_stays_below_unity_on_real_ffmpeg(name):
    bands = STACKED_CURVES[name]
    args = eq.filter_args("custom", bands)
    probes = [b["freq"] for b in bands if b["gain"]] + [50, 150, 400, 2500, 8000]
    for freq in probes:
        assert _gain_db(args, freq) <= 0.5, (name, freq)


@needs_ffmpeg
def test_impulse_is_finite_and_hot_stereo_multitone_does_not_clip_with_stacked_boosts():
    bands = STACKED_CURVES["triple stack"]
    args = eq.filter_args("custom", bands)
    impulse = _ffmpeg_f32(args, [1.0] + [0.0] * 4095)
    assert len(impulse) == 4096 and all(math.isfinite(v) for v in impulse)
    # The steady-state bound is not a transient-peak guarantee, so an impulse is only checked
    # for sanity here: the limiter downstream of the EQ keeps owning transient safety.
    tones = (500.0, 1000.0, 2000.0)
    n = RATE
    left = [sum(math.sin(2 * math.pi * f * i / RATE) for f in tones) / len(tones) for i in range(n)]
    right = [sum(math.sin(2 * math.pi * f * i / RATE + 1) for f in tones) / len(tones) for i in range(n)]
    inter = [v for pair in zip(left, right) for v in pair]
    out = _ffmpeg_f32(args, inter, channels=2)[RATE:]   # skip the settling second half
    assert max(abs(v) for v in out) <= 1.0   # each tone's gain <= 1 and amplitudes sum to 1


def test_eq_bands_setting_validates_strictly_selects_custom_and_round_trips():
    import parametric_eq
    import portal_host_ops
    import settings_catalog
    text = parametric_eq.format_bands(parametric_eq.PRESETS["speech"][1])
    key, bands = settings_catalog.validate_host_setting("eq_bands", text)
    assert key == "eq_bands" and bands == parametric_eq.clamp(parametric_eq.PRESETS["speech"][1])
    bad = ["peak 1000 3 1 on", text.replace("highpass 80", "highpass 10", 1),
           text.replace("peak 300 -2", "peak 300 -16", 1), text.replace("peak 300 -2 1 on", "peak 300 -2 0 on", 1),
           text.replace("highpass", "notch", 1), text + " | peak 1 1 1 on" * 5, text.replace(" on", " maybe", 1),
           "peak 1000 nan 1 on | " * 5 + "peak 1 0 1 on", 5, None]
    for value in bad:
        with pytest.raises(settings_catalog.HostSettingError):
            settings_catalog.validate_host_setting("eq_bands", value)
    cfg, saved = {"eq_preset": "speech"}, []
    out = portal_host_ops.settings_update(cfg, {"key": "eq_bands", "value": text}, save=saved.append)
    assert cfg["eq_preset"] == "custom" and out["eq_preset"] == "custom" and out["eq_bands"] == text
    assert settings_catalog.validate_host_setting("eq_bands", "") == ("eq_bands", [])
    assert settings_catalog.validate_host_setting("eq_preset", "custom") == ("eq_preset", "custom")
    assert settings_catalog.host_setting_values({"eq_bands": "junk"})["eq_bands"] == ""


def test_eq_bands_survive_config_sanitising_and_damage_is_dropped():
    import config_control
    import config_defaults
    import parametric_eq
    good = parametric_eq.clamp(parametric_eq.PRESETS["speech"][1])
    assert config_control.sanitise_config({"eq_bands": good}, config_defaults.DEFAULTS)["eq_bands"] == good
    assert config_control.sanitise_config({"eq_bands": [{"freq": 1}]}, config_defaults.DEFAULTS)["eq_bands"] == []


@pytest.mark.parametrize("gain,expected", [(0.06, -1.0), (0.14, -1.0), (0.16, -2.0), (0.25, -2.0)])
def test_headroom_uses_emitted_gain_precision_for_stacked_fractional_bands(gain, expected):
    bands = [eq.band("peak", 1000, gain, 1)] * 10
    assert eq.headroom_db("custom", bands) == expected
    assert eq.filter_args("custom", bands)[1] == f"volume={expected:.1f}dB"
    assert abs(eq.response_db([1000], "custom", bands)[0]) < 0.001
    assert bands[0]["gain"] == gain  # editor/persistence retain the requested value


def test_response_matches_exact_quantised_frequency_gain_and_q():
    raw = [eq.band("peak", 1000.049, 3.249, 9.9994), eq.band("highpass", 71.249, 0, 0.70749)]
    raw += [eq.band(on=False)] * 4
    emitted = [eq.band("peak", 1000.0, 3.2, 9.999), eq.band("highpass", 71.2, 0, 0.707)]
    emitted += [eq.band(on=False)] * 4
    assert eq.filter_args("custom", raw) == eq.filter_args("custom", emitted)
    assert eq.response_db(SWEEP, "custom", raw) == eq.response_db(SWEEP, "custom", emitted)


@needs_ffmpeg
def test_fractional_stacked_boost_is_compensated_in_real_decoded_audio():
    bands = [eq.band("peak", 1000, 0.06, 1)] * 10
    chain = eq.filter_args("custom", bands)
    assert abs(_gain_db(chain, 1000)) < 0.05
    # Mutation control: previous preamp used raw gains, leaving +0.4 dB.
    assert _gain_db([chain[0], "volume=-0.6dB", *chain[2:]], 1000) > 0.3


def _clip_log(chain) -> str:
    """FFmpeg warnings for a hot 16-bit tone through ``chain``; audio is discarded."""
    source = f"aevalsrc=0.8*sin(2*PI*1000*t):s={RATE}:d=1,aformat=sample_fmts=s16"
    return subprocess.run(["ffmpeg", "-v", "warning", "-nostdin", "-f", "lavfi", "-i", source,
                           "-af", ",".join(chain), "-f", "null", "-"],
                          capture_output=True, text=True, check=True, timeout=20).stderr


@needs_ffmpeg
@pytest.mark.parametrize("kind,freq", [("peak", 1000), ("lowshelf", 4000), ("highshelf", 250)])
@pytest.mark.parametrize("limiter", [True, False])
def test_boosted_eq_never_clips_16_bit_input_inside_the_biquads(monkeypatch, kind, freq, limiter):
    monkeypatch.setattr(eq, "DRIVE_DB", 12.0)  # the shipped drive: the whole boost is let through
    bands = [eq.band(kind, freq, 12, 0.707)] + [eq.band(on=False)] * 5
    chain = eq.filter_args("custom", bands, limiter=limiter)
    assert "clipping" not in _clip_log(chain)
    # Mutation control: without the float prefix the same chain clips.
    assert "clipping" in _clip_log([part for part in chain if part != eq.HEADROOM_FORMAT])
