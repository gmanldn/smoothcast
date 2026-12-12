"""The adjustable dialogue compressor reaches the playback chain only when supplied (#6225)."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import audio_chain
import streamer

SETTINGS = {"threshold_db": -24, "ratio": 3, "makeup_db": 4}


def test_no_setting_or_neutral_setting_keeps_the_existing_multiband_chain():
    default = streamer.audio_filters("dialogue")
    assert streamer.audio_filters("dialogue", compressor=None) == default
    assert streamer.audio_filters("dialogue", compressor={"ratio": 1}) == default
    assert default[0].startswith("mcompand")


def test_supplied_setting_replaces_the_compressor_with_the_limiter_last():
    chain = streamer.audio_filters("dialogue", compressor=SETTINGS)
    assert chain[0].startswith("acompressor=") and chain[-1] == audio_chain.LIMITER
    assert not any(part.startswith("mcompand") for part in chain)


def test_other_profiles_ignore_the_setting_and_gain_still_feeds_the_compressor():
    assert streamer.audio_filters("original", compressor=SETTINGS) == []
    assert streamer.audio_filters("night", compressor=SETTINGS) == streamer.audio_filters("night")
    chain = streamer.audio_filters("dialogue", 3.0, compressor=SETTINGS)
    assert chain[0] == "volume=3dB" and chain[1].startswith("acompressor=")


def test_monitor_chain_carries_the_supplied_compressor():
    chain, _hint = streamer.monitor_summary("dialogue", 0.0, compressor=SETTINGS)
    assert chain[0].startswith("acompressor=") and "makeup=1.585" in chain[0]
    assert streamer.monitor_summary("dialogue", 0.0)[0][0].startswith("mcompand")
