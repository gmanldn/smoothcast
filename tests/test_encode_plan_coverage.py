"""Plan selection, rotation filters and step-down logic of encode_plan (#3098)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import encode_plan as ep
from encode_plan import Capabilities, Media

HW = Capabilities(hw_encoder="h264_vaapi", hw_decodes=frozenset({"h264", "hevc"}))


def vf(plan):
    argv = list(plan.argv)
    return argv[argv.index("-vf") + 1] if "-vf" in argv else None


def test_hardware_chosen_only_when_qualified_and_decodable():
    plan = ep.plan_encode(Media(), HW)
    assert (plan.profile, plan.encoder, plan.preset, plan.height) == ("hardware", "h264_vaapi", "", 1080)
    assert plan.argv == ("-c:v", "h264_vaapi") and "hardware decodes h264" in plan.reason


@pytest.mark.parametrize("media,caps,why", [
    (Media(burn_subtitles=True), HW, "burned subtitles require software frames"),
    (Media(), Capabilities(), "no qualified hardware encoder"),
    (Media(codec="av1"), HW, "hardware cannot decode av1"),
    (Media(burn_subtitles=True), Capabilities(), "burned subtitles require software frames")])
def test_software_fallback_reasons(media, caps, why):
    plan = ep.plan_encode(media, caps)
    assert (plan.profile, plan.encoder, plan.preset, plan.reason) == ("software", "libx264", "veryfast", why)
    assert plan.argv[:6] == ("-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p")


def test_software_plain_8bit_has_no_filter_chain():
    assert vf(ep.plan_encode(Media(), Capabilities())) is None


@pytest.mark.parametrize("rotation,chain", [
    (0, None), (90, "transpose=1"), (180, "transpose=2,transpose=2"), (270, "transpose=2"), (45, None)])
def test_software_rotation_filters(rotation, chain):
    assert vf(ep.plan_encode(Media(rotation=rotation), Capabilities())) == chain


def test_ten_bit_software_converts_to_yuv420p():
    assert vf(ep.plan_encode(Media(bit_depth=10), Capabilities())) == "format=yuv420p"
    assert vf(ep.plan_encode(Media(bit_depth=10, rotation=90), Capabilities())) == "transpose=1,format=yuv420p"


def test_rotated_media_uses_width_as_output_height():
    plan = ep.plan_encode(Media(width=1080, height=1920, rotation=90), Capabilities())
    assert plan.height == 1080
    assert ep.plan_encode(Media(width=1920, height=1080, rotation=270), Capabilities()).height == 1920


def test_hardware_filters_round_trip_through_gpu():
    assert vf(ep.plan_encode(Media(rotation=90), HW)) == "hwdownload,format=nv12,transpose=1,hwupload"
    assert vf(ep.plan_encode(Media(bit_depth=10), HW)) == "hwdownload,format=p010le,format=nv12,hwupload"
    assert vf(ep.plan_encode(Media(bit_depth=10, rotation=180), HW)).startswith("hwdownload,format=p010le,format=nv12,transpose=2,transpose=2")


def test_scaled_plan_adds_scale_and_format_and_clamps_height():
    plan = ep._plan("p", "libx264", 720, "ultrafast", "r", Media(rotation=90, width=1920, height=1080))
    assert vf(plan) == "transpose=1,scale=-2:720,format=yuv420p" and plan.height == 720
    upscale = ep._plan("p", "libx264", 2160, "x", "r", Media())      # never reports a taller picture
    assert upscale.height == 1080 and vf(upscale) is None


def test_hardware_scaling_path():
    plan = ep._plan("p", "h264_vaapi", 720, "", "r", Media())
    assert vf(plan) == "hwdownload,format=nv12,scale=-2:720,hwupload"


def test_plan_sequence_steps_down_in_order():
    seq = ep.plan_sequence(Media(), HW)
    assert [p.profile for p in seq] == ["hardware", "software", "software-720p", "software-480p"]
    assert [p.preset for p in seq] == ["", "veryfast", "ultrafast", "ultrafast"]
    assert seq[1].reason == "hardware path unavailable at runtime"


def test_plan_sequence_variants():
    assert [p.profile for p in ep.plan_sequence(Media(burn_subtitles=True), HW)] == [
        "software", "software-720p", "software-480p"]
    assert [p.profile for p in ep.plan_sequence(Media(width=854, height=480), Capabilities())] == ["software"]
    assert [p.profile for p in ep.plan_sequence(Media(width=1280, height=720), Capabilities())] == [
        "software", "software-480p"]
    # rotated portrait: the 1080-wide frame counts as 1080 tall
    assert len(ep.plan_sequence(Media(width=1080, height=1920, rotation=90), Capabilities())) == 3


def test_choose_prefers_first_plan_when_unmeasured_or_fast():
    plan, degraded = ep.choose(Media(), HW)
    assert plan.profile == "hardware" and degraded is False
    caps = Capabilities(hw_encoder="h264_vaapi", hw_decodes=frozenset({"h264"}), speed={"hardware": ep.MIN_REALTIME})
    assert ep.choose(Media(), caps)[1] is False


def test_choose_steps_down_past_slow_profiles():
    caps = Capabilities(hw_encoder="h264_vaapi", hw_decodes=frozenset({"h264"}),
                        speed={"hardware": 0.5, "software": 1.04, "software-720p": 1.5})
    plan, degraded = ep.choose(Media(), caps)
    assert plan.profile == "software-720p" and degraded is True


def test_choose_returns_lightest_when_nothing_keeps_up():
    caps = Capabilities(speed={"software": 0.2, "software-720p": 0.3, "software-480p": 0.9})
    plan, degraded = ep.choose(Media(), caps)
    assert plan.profile == "software-480p" and degraded is True
    only = ep.choose(Media(width=640, height=360), Capabilities(speed={"software": 0.1}))
    assert only[0].profile == "software" and only[1] is True


def test_diagnostics_shape_and_notice():
    plan = ep.plan_encode(Media(), HW)
    ok = ep.diagnostics(plan, False)
    assert ok == {"profile": "hardware", "encoder": "h264_vaapi", "height": 1080, "preset": "",
                  "reason": plan.reason, "degraded": False, "notice": ""}
    assert "argv" not in ok
    low = ep.diagnostics(ep.plan_sequence(Media(), Capabilities())[-1], True)
    assert low["notice"] == "Using a lighter 480p video profile to keep playback smooth"


def test_dataclasses_are_frozen_and_defaults_not_shared():
    with pytest.raises(AttributeError):
        Media().codec = "x"
    assert Capabilities().speed is not Capabilities().speed
