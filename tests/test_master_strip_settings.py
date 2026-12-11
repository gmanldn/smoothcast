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
