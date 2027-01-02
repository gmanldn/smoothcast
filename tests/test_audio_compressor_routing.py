"""The adjustable dialogue compressor reaches the playback chain only when supplied (#6225)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import audio_chain
import streamer

SETTINGS = {"threshold_db": -24, "ratio": 3, "makeup_db": 4}


def test_no_setting_or_neutral_setting_keeps_the_existing_multiband_chain():
    """Historical test ID; explicit neutral Custom now bypasses legacy DSP."""
    default = streamer.audio_filters("dialogue")
    assert streamer.audio_filters("dialogue", compressor=None) == default
    assert default[0].startswith("mcompand")
    assert streamer.audio_filters("dialogue", compressor={"ratio": 1}) == []


@pytest.mark.parametrize("parameters", [
    {"threshold_db": -24, "ratio": 1},
    {"threshold_db": -24, "ratio": 4, "mix": 0},
    {"threshold_db": 0, "ratio": 4},
    {},
])
def test_explicit_neutral_compressor_has_no_hidden_gain_or_legacy_processing(parameters):
    import loudness

    assert streamer.audio_filters("dialogue", 6.0, compressor=parameters) == []
    assert streamer.audio_filters("dialogue", -6.0, compressor=parameters) == []
    assert streamer.monitor_summary("dialogue", 0.0, compressor=parameters)[0] == []
    assert streamer.audio_filters("dialogue", 6.0, "programme", compressor=parameters) == loudness.filter_args("programme")


def test_bypassed_compressor_preserves_explicit_output_trim():
    chain = streamer.audio_filters("dialogue", compressor={"ratio": 1, "output_gain_db": -3})
    assert chain == ["volume=-3.0dB", audio_chain.LIMITER]


@pytest.mark.parametrize("level", [-40.0, -12.0])
def test_decoded_custom_dry_mix_is_transparent_instead_of_legacy_compression(level):
    chain = streamer.audio_filters("dialogue", 6.0, compressor={"threshold_db": -24, "ratio": 4, "mix": 0})
    assert chain == []
    assert _tone_gain_db(chain, level) == pytest.approx(0.0, abs=0.05)


def test_saved_neutral_custom_preset_bypasses_after_config_roundtrip():
    import settings

    audio = settings.AudioSettings.from_config({"compressor_preset": "custom", "compressor_ratio": 1})
    compressor = streamer.dialogue_preset(audio)
    assert compressor is not None
    assert streamer.audio_filters("dialogue", compressor=compressor) == []
    assert streamer.audio_filters("dialogue", compressor=streamer.dialogue_preset(settings.AudioSettings()))


def test_supplied_setting_replaces_the_compressor_with_the_limiter_last():
    chain = streamer.audio_filters("dialogue", compressor=SETTINGS)
    assert chain[0].startswith("acompressor=") and chain[-1] == audio_chain.LIMITER
    assert not any(part.startswith("mcompand") for part in chain)
    # measured: loud tone is pulled down by the supplied 3:1 above -24 dB, quiet tone gets the makeup
    assert _tone_gain_db(chain, -40.0) == pytest.approx(4.0, abs=0.7)
    assert _tone_gain_db(chain, -12.0) < _tone_gain_db(chain, -40.0) - 5.0


def test_other_profiles_ignore_the_setting_and_gain_still_feeds_the_compressor():
    assert streamer.audio_filters("original", compressor=SETTINGS) == []
    assert streamer.audio_filters("night", compressor=SETTINGS) == streamer.audio_filters("night")
    chain = streamer.audio_filters("dialogue", 3.0, compressor=SETTINGS)
    assert chain[0] == "volume=3dB" and chain[1].startswith("acompressor=")


def _tone_gain_db(chain, level_db):
    """Measured steady-state gain (dB) a real FFmpeg run applies to a 1 kHz tone at ``level_db``."""
    import math
    import shutil
    import subprocess
    np = pytest.importorskip("numpy")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    pre = f"volume={10 ** (level_db / 20) * 8:.6f}"              # lavfi sine peaks at 0.125
    def rms(filters):
        cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=3",
               "-af", ",".join([pre, *filters]), "-f", "f32le", "-ac", "1", "-"]
        out = np.frombuffer(subprocess.run(cmd, capture_output=True, check=True, timeout=60).stdout, dtype="<f4")[48000:]
        return float(np.sqrt(np.mean(out ** 2)))
    return 20 * math.log10(rms(chain) / rms([]))


def test_monitor_chain_carries_the_supplied_compressor():
    """Measured: below the -24 dB threshold the supplied 4 dB makeup is what the monitor chain does
    to audio, while the default multiband chain does something audibly different."""
    chain, _hint = streamer.monitor_summary("dialogue", 0.0, compressor=SETTINGS)
    default, _hint = streamer.monitor_summary("dialogue", 0.0)
    assert _tone_gain_db(chain, -40.0) == pytest.approx(4.0, abs=0.7)
    assert abs(_tone_gain_db(default, -40.0) - 4.0) > 1.5


def test_catalogued_compressor_presets_select_real_dsp_and_keep_legacy_default():
    """Historical test ID; the default is now the spike-taming preset and legacy stays selectable."""
    import config_defaults
    import dialogue_compressor
    import settings
    import settings_catalog

    key = "compressor_preset"
    shipped = dialogue_compressor.settings_for(dialogue_compressor.DEFAULT_PRESET)
    assert config_defaults.DEFAULTS[key] == dialogue_compressor.DEFAULT_PRESET
    assert streamer.dialogue_preset(settings.AudioSettings.from_config({})) == shipped
    assert streamer.dialogue_preset(settings.AudioSettings.from_config({key: "legacy"})) is None
    for name in dialogue_compressor.PRESETS:
        assert settings_catalog.validate_host_setting(key, name) == (key, name)
        audio = settings.AudioSettings.from_config({key: name})
        assert streamer.dialogue_preset(audio) == dialogue_compressor.settings_for(name)
        chain = streamer.audio_filters("dialogue", compressor=streamer.dialogue_preset(audio))
        assert chain[0].startswith("acompressor=")
        assert chain[-1] == audio_chain.LIMITER
    assert streamer.dialogue_preset(settings.AudioSettings.from_config({key: "invalid"})) == shipped


def test_saved_compressor_preset_roundtrip_and_invalid_snapshot():
    import dataclasses

    raw = dict(file="film.mkv", mode="transcode", offset=0.0, duration=120.0,
               device="TV", title="Film", compressor_preset="warm")
    state = streamer._checked_state(raw)
    restored = streamer._checked_state(dataclasses.asdict(state))
    assert streamer.state_master_strip(restored).compressor_preset == "warm"
    assert streamer.dialogue_preset(streamer.state_master_strip(restored)) is not None
    broken = streamer._checked_state({**raw, "compressor_preset": "volume=100dB"})
    assert streamer.state_master_strip(broken).compressor_preset == "dialogue_spikes"
    # A cast started before presets existed keeps the multiband sound it was playing.
    old = streamer._checked_state({key: value for key, value in raw.items() if key != "compressor_preset"})
    assert streamer.dialogue_preset(streamer.state_master_strip(old)) is None


@pytest.mark.parametrize("name,min_contrast,max_contrast", [
    ("dialogue_spikes", 18, 22), ("broadcast", 12, 16), ("warm", 4, 8), ("cinema", 3, 7),
    ("late_night", 20, 24), ("spoken_word", 14, 18), ("music_gentle", 0.5, 3),
])
def test_named_compressor_presets_measurably_reduce_loud_quiet_contrast(name, min_contrast, max_contrast):
    import math
    import shutil
    import struct
    import subprocess
    import settings

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg required for decoded compressor measurement")
    chain = streamer.audio_filters("dialogue", compressor=streamer.dialogue_preset(
        settings.AudioSettings.from_config({"compressor_preset": name})))

    def rms_db(level, filters):
        command = [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                   "sine=frequency=1000:sample_rate=48000:duration=1",
                   "-af", ",".join([f"volume={level}dB", *filters]),
                   "-f", "f32le", "-acodec", "pcm_f32le", "-"]
        data = subprocess.check_output(command, timeout=10)
        samples = [value[0] for value in struct.iter_unpack("<f", data)][24000:43200]
        return 20 * math.log10(math.sqrt(sum(v * v for v in samples) / len(samples)))

    quiet_gain = rms_db(-20, chain) - rms_db(-20, [])
    loud_gain = rms_db(14, chain) - rms_db(14, [])
    assert min_contrast <= quiet_gain - loud_gain <= max_contrast


def test_media_presets_are_distinct_and_safe():
    import dialogue_compressor as comp
    assert comp.PRESETS["late_night"][1]["ratio"] > comp.PRESETS["cinema"][1]["ratio"]
    assert comp.PRESETS["music_gentle"][1]["attack_ms"] > comp.PRESETS["spoken_word"][1]["attack_ms"]
    chains = [tuple(comp.filter_args(comp.settings_for(name))) for name in comp.PRESETS]
    assert len(set(chains)) == len(chains)
    assert all(chain[-1] == comp.LIMITER for chain in chains)
