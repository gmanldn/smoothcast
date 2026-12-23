"""A receiver that decodes a codec profile also decodes the lower profiles of that codec."""
import pytest

from fakecast.profiles import supports

H264 = {"codec": "h264", "level": "4.1", "width": 1280, "height": 720, "fps": 30}


@pytest.mark.parametrize("profile", ["baseline", "constrained baseline", "main", "high", "HIGH"])
def test_h264_high_receiver_accepts_every_h264_profile_up_to_high(profile):
    assert supports("chromecast-gen2", {**H264, "profile": profile})


@pytest.mark.parametrize("profile", ["high 10", "high10", "", "bogus"])
def test_h264_high_receiver_still_refuses_profiles_above_high_or_unknown(profile):
    assert not supports("chromecast-gen2", {**H264, "profile": profile})


def test_h265_main10_receiver_accepts_main_and_main10_only():
    stream = {"codec": "h265", "level": "5.1", "width": 3840, "height": 2160, "fps": 30}
    assert supports("chromecast-ultra", {**stream, "profile": "main"})
    assert not supports("chromecast-ultra", {**stream, "profile": "rext"})


def test_vp9_profiles_are_not_a_ladder():
    stream = {"codec": "vp9", "level": "5.1", "width": 1920, "height": 1080, "fps": 30}
    assert supports("chromecast-ultra", {**stream, "profile": "0"})
    assert not supports("chromecast-ultra", {**stream, "profile": "1"})


def test_a_lower_limit_never_admits_a_higher_h264_profile():
    from fakecast.profiles import _profile_fits
    assert _profile_fits("h264", "high", "main")
    assert not _profile_fits("h264", "main", "high")
    assert not _profile_fits("h264", "baseline", "main")


def test_ladder_applies_to_h264_only():
    from fakecast.profiles import _profile_fits
    assert not _profile_fits("h265", "high", "main")
