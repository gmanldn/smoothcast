"""Every reported Cast model maps to exactly its documented profile (#11).

A wrong row widens what a receiver is sent (4K HEVC to a baseline stick) or narrows it
for no reason, so the whole table, its normalisation limits and the capability classes
are pinned by value.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from capability_plan import CAST_BASELINE  # noqa: E402
from receiver_profiles import profile_for_cast_model as profile  # noqa: E402

UHD = "uhd"
AUDIO = "audio"
BASE = "baseline"

TABLE = {
    "Chromecast Ultra": ("Chromecast Ultra", UHD),
    "Chromecast with Google TV": ("Chromecast with Google TV", BASE),
    "Chromecast with Google TV (HD)": ("Chromecast with Google TV (HD)", BASE),
    "Google TV Streamer": ("Google TV Streamer", UHD),
    "Nest Audio": ("Nest Audio", AUDIO),
    "Google Nest Audio": ("Nest Audio", AUDIO),
    "Nest Mini": ("Nest Mini", AUDIO),
    "Google Nest Mini": ("Nest Mini", AUDIO),
    "Home Mini": ("Google Home Mini", AUDIO),
    "Google Home Mini": ("Google Home Mini", AUDIO),
    "Google Home": ("Google Home", AUDIO),
}


def kind(caps):
    if caps == CAST_BASELINE:
        return BASE
    if caps.video_codecs == frozenset():
        return AUDIO
    return UHD


def test_every_known_model_gets_its_label_and_class():
    for model, (label, expected) in TABLE.items():
        got_label, caps = profile(model)
        assert (got_label, kind(caps)) == (label, expected), model


def test_the_capability_classes_are_exactly_as_documented():
    _, uhd = profile("Chromecast Ultra")
    assert uhd.video_codecs == frozenset({"h264", "hevc", "vp9"})
    assert uhd.containers == frozenset({"mp4", "webm"})
    assert uhd.max_height == 2160 and uhd.hdr is True and uhd.seekable is True
    assert uhd.audio_codecs == frozenset({"aac", "mp3", "opus", "vorbis", "flac"})
    _, audio = profile("Nest Audio")
    assert audio.video_codecs == frozenset() and audio.max_height is None and audio.hdr is False
    assert audio.audio_codecs == frozenset({"aac", "mp3", "opus", "vorbis", "flac"})
    assert CAST_BASELINE.video_codecs == frozenset({"h264"}) and CAST_BASELINE.hdr is False


def test_unknown_or_ambiguous_models_get_the_conservative_baseline():
    for model in ("Chromecast", "Chromecast Ultra 2", "My Chromecast Ultra", "ultra",
                  "Google", "", None, 5, b"Chromecast Ultra", ["Chromecast Ultra"]):
        assert profile(model) == ("Google Cast receiver", CAST_BASELINE), model


def test_the_manufacturer_never_widens_the_profile():
    assert profile("Chromecast", "Google Inc.") == ("Google Cast receiver", CAST_BASELINE)
    assert profile("Chromecast Ultra", "Evil") == profile("Chromecast Ultra")


def test_case_and_whitespace_are_normalised_but_nothing_else():
    assert profile("  chromecast   ULTRA ")[0] == "Chromecast Ultra"


def test_unprintable_or_non_ascii_models_are_never_matched():
    assert profile("Chromecast Ultra\n")[0] == "Google Cast receiver"  # control chars even if whitespace
    assert profile("Chromecast\tUltra")[0] == "Google Cast receiver"
    assert profile("Chromecast Ultra\x00")[0] == "Google Cast receiver"
    assert profile("Chromecast\x07 Ultra")[0] == "Google Cast receiver"
    assert profile("Chromecast Ultrà")[0] == "Google Cast receiver"
    assert profile("Chromecast Ultra\u200b")[0] == "Google Cast receiver"


def test_the_length_limit_is_128_characters_inclusive():
    exact = "Chromecast Ultra" + " " * (128 - len("Chromecast Ultra"))
    assert len(exact) == 128 and profile(exact)[0] == "Chromecast Ultra"
    assert profile(exact + " ")[0] == "Google Cast receiver"
