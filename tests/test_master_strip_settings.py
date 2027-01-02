"""Live master-strip settings contract (#5044): the Top/Mid/Bass/Trim values and the
autogain/manual mode are durable, bounded and validated through the existing
settings catalogue (#2094/#635) instead of a second ad-hoc config path.

The strip *model* and its FFmpeg chain are protected separately; this oracle pins the
persistence/reachability contract: declared defaults, catalogue bounds that match the
tone authority, choice values that match the model modes, and typed bounded reads.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import config_defaults
import settings_catalog
import tone_knobs

BAND_KEYS = (("strip_bass", "bass"), ("strip_mid", "mid"), ("strip_top", "treble"))
STRIP_KEYS = tuple(key for key, _control in BAND_KEYS) + ("strip_trim", "strip_mode")


def test_every_strip_setting_is_declared_and_catalogued():
    for key in STRIP_KEYS:
        assert key in config_defaults.DEFAULTS
        assert key in settings_catalog.HOST_CONTROLS
        assert key not in settings_catalog.HOST_LOCAL_ONLY


def test_number_controls_are_bounded_to_the_tone_authority_and_persist_zero_defaults():
    import settings

    assert settings.STRIP_DB == tone_knobs.MAX_DB
    for key, _control in (*BAND_KEYS, ("strip_trim", "trim")):
        descriptor = settings_catalog.HOST_CONTROLS[key]
        assert descriptor["group"] == "Audio" and descriptor["apply_timing"]
        assert descriptor["kind"] == "number" and descriptor["unit"] == "dB"
        assert descriptor["default"] == config_defaults.DEFAULTS[key] == 0.0
        assert (descriptor["min"], descriptor["max"]) == (-tone_knobs.MAX_DB, tone_knobs.MAX_DB)
        for good in (0, 12, -12, 3.5, "3.5"):
            _key, value = settings_catalog.validate_host_setting(key, good)
            assert value == float(good) and tone_knobs.clamp(value) == float(good)
        for bad in (13, -13, "x", True, float("nan"), None):
            with pytest.raises(settings_catalog.HostSettingError):
                settings_catalog.validate_host_setting(key, bad)


def test_mode_is_a_bounded_choice_of_the_model_modes():
    import settings

    descriptor = settings_catalog.HOST_CONTROLS["strip_mode"]
    assert descriptor["kind"] == "choice" and descriptor["apply_timing"]
    assert descriptor["default"] == config_defaults.DEFAULTS["strip_mode"] == "autogain"
    assert tuple(value for _label, value in descriptor["choices"]) == settings.STRIP_MODES
    for value in settings.STRIP_MODES:
        assert settings_catalog.validate_host_setting("strip_mode", value)[1] == value
    with pytest.raises(settings_catalog.HostSettingError):
        settings_catalog.validate_host_setting("strip_mode", "boost")


def test_audio_group_carries_bounded_strip_state():
    from settings import AudioSettings

    group = AudioSettings.from_config({"strip_mode": "manual", "strip_bass": 4, "strip_mid": -3,
                                       "strip_top": 99, "strip_trim": "junk"})
    assert (group.strip_mode, group.strip_bass, group.strip_mid) == ("manual", 4.0, -3.0)
    assert group.strip_top == tone_knobs.MAX_DB and group.strip_trim == 0.0
    default = AudioSettings.from_config({})
    assert (default.strip_mode, default.strip_bass, default.strip_mid,
            default.strip_top, default.strip_trim) == ("autogain", 0.0, 0.0, 0.0, 0.0)
    assert AudioSettings.from_config({"strip_mode": "boost"}).strip_mode == "autogain"


def test_catalogued_values_reach_the_saved_config_unchanged():
    cfg = dict(config_defaults.DEFAULTS)
    for key, value in (("strip_bass", -6.0), ("strip_mid", 2.5),
                       ("strip_top", 12.0), ("strip_trim", -1.5), ("strip_mode", "manual")):
        _key, safe = settings_catalog.validate_host_setting(key, value)
        cfg[key] = safe
    published = settings_catalog.host_setting_values(cfg)
    assert (published["strip_bass"], published["strip_mid"]) == (-6.0, 2.5)
    assert (published["strip_top"], published["strip_trim"]) == (12.0, -1.5)
    assert published["strip_mode"] == "manual"


def test_manual_master_filters_use_validated_settings_and_preserve_default():
    import settings
    import streamer

    neutral = settings.AudioSettings.from_config({})
    assert streamer.master_strip_filters(neutral) == []
    assert streamer.master_strip_filters(None) == []
    auto = settings.AudioSettings.from_config({"strip_bass": 6, "strip_trim": 3})
    assert streamer.master_strip_filters(auto) == []
    manual = settings.AudioSettings.from_config({"strip_mode": "manual", "strip_bass": 6,
                                                  "strip_mid": -3, "strip_trim": 2})
    assert streamer.master_strip_filters(manual) == [
        tone_knobs.HEADROOM_FORMAT, "bass=g=6.0:f=100:w=0.7", "equalizer=f=1000:t=q:w=0.8:g=-3.0",
        "volume=2.0dB", tone_knobs.LIMITER]
    cuts = settings.AudioSettings.from_config({"strip_mode": "manual", "strip_trim": -4})
    assert streamer.master_strip_filters(cuts) == ["volume=-4.0dB"]


def test_master_strip_session_roundtrip_rebuilds_safe_filters():
    import dataclasses
    import streamer

    raw = dict(file="film.mkv", mode="transcode", offset=0.0, duration=120.0,
               device="TV", title="Film", strip_mode="manual", strip_bass=3.5,
               strip_mid=-2.0, strip_top=1.0, strip_trim=-3.0)
    state = streamer._checked_state(raw)
    saved = streamer._checked_state(dataclasses.asdict(state))
    assert streamer.master_strip_filters(streamer.state_master_strip(saved)) == [
        tone_knobs.HEADROOM_FORMAT, "bass=g=3.5:f=100:w=0.7", "equalizer=f=1000:t=q:w=0.8:g=-2.0",
        "treble=g=1.0:f=10000:w=0.7", "volume=-3.0dB", tone_knobs.LIMITER]
    damaged = streamer._checked_state({**raw, "strip_bass": "volume=100dB", "strip_trim": 999})
    assert streamer.state_master_strip(damaged).strip_bass == 0
    assert streamer.state_master_strip(damaged).strip_trim == 12
    old = streamer._checked_state({k: v for k, v in raw.items() if not k.startswith("strip_")})
    assert streamer.master_strip_filters(streamer.state_master_strip(old)) == []


@pytest.mark.parametrize("key,gain,frequency,expected,tolerance", [
    ("strip_trim", -6, 1000, -6, 0.1),
    ("strip_mid", -3, 1000, -3, 0.15),
    ("strip_bass", 6, 30, 6, 1.0),
    ("strip_top", 6, 18000, 6, 1.0),
])
def test_manual_master_changes_actual_decoded_audio(key, gain, frequency, expected, tolerance):
    import math
    import shutil
    import struct
    import subprocess
    import settings
    import streamer

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is required for decoded master-strip proof")

    def rms(filters, hz):
        cmd = [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
               f"sine=frequency={hz}:sample_rate=48000:duration=0.6"]
        if filters:
            cmd += ["-af", ",".join(filters)]
        data = subprocess.check_output(cmd + ["-f", "f32le", "-acodec", "pcm_f32le", "-"], timeout=10)
        samples = [v[0] for v in struct.iter_unpack("<f", data)][4800:-4800]
        return math.sqrt(sum(v*v for v in samples)/len(samples))

    manual = settings.AudioSettings.from_config({"strip_mode": "manual", key: gain})
    filters = streamer.master_strip_filters(manual)
    assert 20 * math.log10(rms(filters, frequency) / rms([], frequency)) == pytest.approx(expected, abs=tolerance)
    if key in ("strip_bass", "strip_top"):
        assert 20 * math.log10(rms(filters, 1000) / rms([], 1000)) == pytest.approx(0, abs=0.5)


@pytest.mark.parametrize("key,frequency", [("strip_mid", 1000), ("strip_top", 15000)])
def test_boosted_manual_master_does_not_clip_16_bit_sources_inside_the_biquads(key, frequency):
    """#9555: an s16 source left the biquad in s16p, so the limiter received a squared wave."""
    import math
    import shutil
    import struct
    import subprocess
    import settings
    import streamer

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is required for decoded master-strip proof")
    manual = settings.AudioSettings.from_config({"strip_mode": "manual", key: 12})
    chain = ["volume=4", "aformat=sample_fmts=s16", *streamer.master_strip_filters(manual)]  # -6 dBFS
    data = subprocess.check_output(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=1",
         "-af", ",".join(chain), "-f", "f32le", "-"], timeout=10)
    tail = [v[0] for v in struct.iter_unpack("<f", data)][24000:]
    step = 2 * math.pi * frequency / 48000
    cos = 2 * sum(v * math.cos(step * i) for i, v in enumerate(tail)) / len(tail)
    sin = 2 * sum(v * math.sin(step * i) for i, v in enumerate(tail)) / len(tail)
    residue = sum((v - cos * math.cos(step * i) - sin * math.sin(step * i)) ** 2 for i, v in enumerate(tail))
    assert math.sqrt(residue / sum(v * v for v in tail)) < 0.05  # clipped: about 0.23


def test_eq_settings_defaults_are_neutral_and_validated():
    import config_defaults
    import parametric_eq as eq
    import settings
    d = settings.AudioSettings.from_config({})
    assert (d.eq_preset, d.eq_bypass) == ("flat", False)
    assert eq.filter_args(d.eq_preset, d.eq_curve(), d.eq_bypass) == []
    assert config_defaults.DEFAULTS["eq_preset"] == "flat" and config_defaults.DEFAULTS["eq_bypass"] is False
    bad = settings.AudioSettings.from_config({"eq_preset": "nope", "eq_bypass": "yes", "eq_bands": "x"})
    assert (bad.eq_preset, bad.eq_bypass, bad.eq_curve()) == ("flat", False, eq.PRESETS["flat"][1])
    wild = [{"type": "peak", "freq": 1e9, "gain": 99, "q": -1}] + [eq.band()] * 5
    got = settings.AudioSettings.from_config({"eq_preset": "custom", "eq_bands": wild, "eq_bypass": True})
    assert got.eq_preset == "custom" and got.eq_bypass is True
    assert got.eq_curve()[0]["freq"] == eq.FREQ_MAX and got.eq_curve()[0]["gain"] == eq.GAIN_MAX_DB
    assert eq.filter_args(got.eq_preset, got.eq_curve(), got.eq_bypass) == []
    assert settings.AudioSettings.from_config({"eq_preset": "speech"}).eq_preset == "speech"


def _custom_eq_audio():
    import parametric_eq
    import settings
    bands = parametric_eq.flat()
    bands[3]["gain"] = 5.0
    return settings.AudioSettings.from_config({
        "compressor_preset": "custom", "compressor_ratio": 4, "compressor_threshold_db": -30,
        "eq_preset": "custom", "eq_bands": bands})


def test_custom_compressor_reaches_the_dialogue_chain():
    import streamer
    values = streamer.dialogue_preset(_custom_eq_audio())
    assert values["ratio"] == 4.0 and values["threshold_db"] == -30.0
    chain = streamer.audio_filters("dialogue", 0.0, "off", values)
    assert chain.count(tone_knobs.LIMITER) == 1 and chain[-1] == tone_knobs.LIMITER
    assert streamer.dialogue_preset(None) is None
    import settings
    legacy = settings.AudioSettings.from_config({"compressor_preset": "legacy"})
    assert streamer.dialogue_preset(legacy) is None


def test_eq_filters_flat_bypass_and_none_are_empty_and_eq_adds_no_limiter():
    import settings
    import streamer
    assert streamer.eq_filters(None) == [] and streamer.eq_filters(settings.AudioSettings()) == []
    import dataclasses

    import parametric_eq
    audio = _custom_eq_audio()
    bands = parametric_eq.flat()
    bands[3]["gain"] = -5.0  # cut only: nothing can exceed full scale, so no limiter
    cut = streamer.eq_filters(dataclasses.replace(
        audio, eq_bands=settings.AudioSettings.from_config({"eq_bands": bands}).eq_bands))
    assert cut and tone_knobs.LIMITER not in cut
    assert streamer.eq_filters(dataclasses.replace(audio, eq_bypass=True)) == []


def test_eq_boost_reaches_the_output_under_one_final_limiter():
    import streamer
    eq = streamer.eq_filters(_custom_eq_audio())
    # Harder EQ (#9382): the boost is not cancelled by a preamp; the limiter guards it.
    assert any(part.endswith(":g=5.0") for part in eq)
    assert not any(part.startswith("volume=") for part in eq)
    assert eq[-1] == tone_knobs.LIMITER and eq.count(tone_knobs.LIMITER) == 1


def _boosted_strip_and_eq(strip_gain=6):
    import dataclasses
    return dataclasses.replace(_custom_eq_audio(), strip_mode="manual", strip_mid=strip_gain)


def test_boosted_eq_and_boosted_strip_share_one_final_limiter():
    import streamer
    audio = _boosted_strip_and_eq()
    chain = streamer.eq_filters(audio) + streamer.master_strip_filters(audio)
    assert chain[-1] == tone_knobs.LIMITER and chain.count(tone_knobs.LIMITER) == 1


def test_eq_keeps_its_limiter_when_the_strip_only_cuts():
    import streamer
    audio = _boosted_strip_and_eq(-6)
    assert tone_knobs.LIMITER not in streamer.master_strip_filters(audio)
    assert streamer.eq_filters(audio)[-1] == tone_knobs.LIMITER


def test_both_boosts_stay_under_full_scale_in_real_ffmpeg():
    import shutil
    import struct
    import subprocess
    import streamer

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is required for the decoded peak check")
    audio = _boosted_strip_and_eq(12)
    frequency = audio.eq_curve()[3]["freq"]
    chain = ["volume=7.6", "aformat=sample_fmts=s16",  # sine is -18 dBFS: about -0.4 dBFS here
             *streamer.eq_filters(audio), *streamer.master_strip_filters(audio)]
    data = subprocess.check_output(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration=1",
         "-af", ",".join(chain), "-f", "f32le", "-"], timeout=10)
    assert max(abs(v[0]) for v in struct.iter_unpack("<f", data)) <= 1.0


def test_custom_compressor_and_eq_survive_the_session_snapshot():
    import dataclasses
    import streamer
    audio = _custom_eq_audio()
    raw = dict(file="film.mkv", mode="transcode", offset=0.0, duration=120.0, device="TV",
               title="Film", **streamer._audio_snapshot(audio))
    saved = streamer._checked_state(dataclasses.asdict(streamer._checked_state(raw)))
    restored = streamer.state_master_strip(saved)
    assert streamer.eq_filters(restored) == streamer.eq_filters(audio)
    assert streamer.dialogue_preset(restored) == streamer.dialogue_preset(audio)
    old = streamer._checked_state({k: v for k, v in raw.items()
                                   if not k.startswith(("eq_", "compressor_"))})
    neutral = streamer.state_master_strip(old)
    assert streamer.eq_filters(neutral) == [] and streamer.dialogue_preset(neutral) is None
    damaged = streamer._checked_state({**raw, "eq_bands": "volume=100dB;[", "eq_preset": "x"})
    assert streamer.eq_filters(streamer.state_master_strip(damaged)) == []


@pytest.mark.parametrize("payload,expected", [
    ("[" * 10000 + "]" * 10000, None),
    ("malformed", None),
    ("null", None),
    ('{"gain": 4}', None),
    ('[{"gain": 4}]', [{"gain": 4}]),
])
def test_saved_eq_json_rejects_malformed_or_deeply_nested_payloads(payload, expected):
    from types import SimpleNamespace
    import streamer

    assert streamer._saved_eq_bands(SimpleNamespace(eq_bands=payload)) == expected


@pytest.mark.parametrize("key", ["strip_bass", "strip_mid", "strip_top", "strip_trim"])
def test_turning_a_tone_control_in_autogain_switches_to_manual_and_reaches_the_filters(key):
    import portal_host_ops
    import settings
    import streamer

    cfg = {"strip_mode": "autogain"}
    values = portal_host_ops.settings_update(cfg, {"key": key, "value": -6}, save=lambda _cfg: None)
    assert cfg["strip_mode"] == values["strip_mode"] == "manual"
    assert streamer.master_strip_filters(settings.AudioSettings.from_config(cfg))


def test_resetting_a_tone_control_to_neutral_keeps_autogain():
    import portal_host_ops

    cfg = {"strip_mode": "autogain"}
    portal_host_ops.settings_update(cfg, {"key": "strip_bass", "value": 0}, save=lambda _cfg: None)
    assert cfg["strip_mode"] == "autogain"
