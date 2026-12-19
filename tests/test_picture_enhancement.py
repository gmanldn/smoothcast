"""Capability-gated picture enhancement policy; no user media or receiver."""
from __future__ import annotations

import shutil
import subprocess
from unittest.mock import patch

import pytest

import picture_adjustments as picture
import picture_probe as probe
import config_control
import config_defaults
import settings_catalog
import streamer
import portal_video_panel


@pytest.mark.parametrize("preset", ["off", None, True, [], "sharpen;evil"])
def test_neutral_or_invalid_never_spawns(preset):
    with patch.object(probe.subprocess, "run") as run:
        plan = probe.enhancement_plan(preset, "ffmpeg")
    assert not plan.filters
    assert bool(plan.reason) == (preset != "off")
    run.assert_not_called()


def test_missing_binary_never_spawns():
    with patch.object(probe.subprocess, "run") as run:
        plan = probe.enhancement_plan("restore", None)
    assert not plan.filters and plan.reason
    run.assert_not_called()


@pytest.mark.parametrize("preset,names", [
    ("sharpen", ["unsharp"]), ("denoise", ["hqdn3d"]), ("deband", ["deband"]),
    ("restore", ["hqdn3d", "deband", "unsharp"]),
])
def test_exact_bounded_graph_is_probed(preset, names):
    with patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
        plan = probe.enhancement_plan(preset, "/selected/ffmpeg")
    assert not plan.reason
    assert [item.split("=")[0] for item in plan.filters] == names
    args, kwargs = run.call_args
    command = args[0]
    assert command[0] == "/selected/ffmpeg"
    assert command[command.index("-vf") + 1] == ",".join(plan.filters)
    assert command[command.index("-frames:v") + 1] == "4"
    assert command[command.index("-i") + 1] == "testsrc2=size=128x96:rate=24"
    assert kwargs["timeout"] == 5 and not kwargs.get("shell")


@pytest.mark.parametrize("failure", [OSError(), subprocess.TimeoutExpired("ffmpeg", 5), ValueError()])
def test_probe_exception_bypasses_entire_graph(failure):
    with patch.object(probe.subprocess, "run", side_effect=failure):
        plan = probe.enhancement_plan("restore", "ffmpeg")
    assert not plan.filters and plan.reason


def test_graph_rejection_does_not_partially_apply():
    with patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
        plan = probe.enhancement_plan("restore", "ffmpeg")
    assert not plan.filters and plan.reason


@pytest.mark.parametrize("preset", ["sharpen", "denoise", "deband", "restore"])
def test_real_ffmpeg_synthetic_graph_smoke(preset):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable for optional synthetic graph smoke")
    listing = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=5, check=True)
    available = {parts[1] for line in listing.stdout.splitlines()
                 if len(parts := line.split()) >= 3 and len(parts[0]) == 3}
    required = {"testsrc2"} | {
        picture._ENHANCEMENT_FILTERS[name].split("=")[0]
        for name in picture.ENHANCEMENT_PRESETS[preset]
    }
    if not required.issubset(available):
        pytest.skip("Optional FFmpeg filters absent: " + ", ".join(sorted(required - available)))
    plan = probe.enhancement_plan(preset, ffmpeg)
    assert plan.filters, plan.reason
    assert not plan.reason
    assert len(plan.filters) == len(picture.ENHANCEMENT_PRESETS[preset])


# GPU (libplacebo) capability: optional, never a dependency, CPU graph stays the fallback (#6380).
def test_gpu_probe_without_binary_never_spawns():
    with patch.object(probe.subprocess, "run") as run:
        status = probe.gpu_enhancement_status(None)
    assert not status.available and status.reason
    run.assert_not_called()


def test_gpu_probe_initialises_exactly_one_bounded_vulkan_libplacebo_graph():
    with patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
        status = probe.gpu_enhancement_status("/selected/ffmpeg")
    assert status.available and not status.reason
    args, kwargs = run.call_args
    command = args[0]
    assert command[0] == "/selected/ffmpeg"
    assert "vulkan" in command[command.index("-init_hw_device") + 1]
    assert "libplacebo" in command[command.index("-vf") + 1]
    assert command[command.index("-frames:v") + 1] == "2"
    assert command[command.index("-i") + 1] == "testsrc2=size=128x96:rate=24"
    assert kwargs["timeout"] == 8 and not kwargs.get("shell")
    assert "-f" in command and command[-3:] == ["-f", "null", "-"]


@pytest.mark.parametrize("outcome", [
    subprocess.CompletedProcess([], 1), OSError(), ValueError(),
    subprocess.TimeoutExpired("ffmpeg", 8)])
def test_gpu_probe_failure_reports_unavailable_and_never_raises(outcome):
    kwargs = ({"side_effect": outcome} if isinstance(outcome, Exception)
              else {"return_value": outcome})
    with patch.object(probe.subprocess, "run", **kwargs):
        status = probe.gpu_enhancement_status("ffmpeg")
    assert not status.available and "CPU" in status.reason


def test_gpu_probe_is_independent_of_the_cpu_plan():
    with patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
        assert not probe.gpu_enhancement_status("ffmpeg").available
    with patch.object(probe.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
        assert probe.enhancement_plan("restore", "ffmpeg").filters


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_ffmpeg_gpu_probe_answers_without_raising():
    status = probe.gpu_enhancement_status(shutil.which("ffmpeg"))
    assert isinstance(status.available, bool)
    assert status.available or status.reason


def test_enhancement_preset_is_typed_per_film_and_hostile_values_mean_off():
    from src import picture_adjustments as pa
    assert pa.enhancement_preset(None, "/a.mkv") == "off"
    cfg = {"picture_enhancement": "denoise",
           "picture_by_file": {"/b.mkv": {"picture_enhancement": "restore"},
                               "/c.mkv": {"picture_enhancement": "bogus"},
                               "/d.mkv": {"picture_enhancement": ["sharpen"]}}}
    assert pa.enhancement_preset(cfg, "/a.mkv") == "denoise"
    assert pa.enhancement_preset(cfg, "/b.mkv") == "restore"
    assert pa.enhancement_preset(cfg, "/c.mkv") == "denoise"   # unknown preset never overrides
    assert pa.enhancement_preset(cfg, "/d.mkv") == "denoise"
    assert pa.enhancement_preset({"picture_enhancement": 3}, None) == "off"


def test_direct_play_only_when_no_colour_or_enhancement_is_requested():
    from src import picture_adjustments as pa
    assert pa.direct_play_allowed(None, "/a.mkv")
    assert pa.direct_play_allowed({"picture_enhancement": "off"}, "/a.mkv")
    assert not pa.direct_play_allowed({"picture_enhancement": "sharpen"}, "/a.mkv")
    assert not pa.direct_play_allowed({"picture_contrast": 1.2}, "/a.mkv")
    cfg = {"picture_by_file": {"/b.mkv": {"picture_enhancement": "deband"}}}
    assert pa.direct_play_allowed(cfg, "/a.mkv")
    assert not pa.direct_play_allowed(cfg, "/b.mkv")


def test_cast_enhancement_is_a_validated_video_setting_and_neutral_by_default():
    assert config_defaults.DEFAULTS["picture_enhancement"] == "off"
    for choice in picture.ENHANCEMENT_PRESETS:
        assert settings_catalog.validate_host_setting("picture_enhancement", choice) == (
            "picture_enhancement", choice)
    with pytest.raises(settings_catalog.HostSettingError):
        settings_catalog.validate_host_setting("picture_enhancement", "unsharp=100")
    assert config_control.sanitise_config(
        {"picture_enhancement": "restore"}, config_defaults.DEFAULTS
    )["picture_enhancement"] == "restore"
    by_file = config_control.sanitise_config(
        {"picture_by_file": {"/film.mkv": {"picture_enhancement": "deband"}}},
        config_defaults.DEFAULTS,
    )
    assert picture.enhancement_preset(by_file, "/film.mkv") == "deband"
    assert 'id="videoSetting-picture_enhancement"' in portal_video_panel.panel_html()
    assert 'data-video-mirror="hostSetting-picture_enhancement"' in portal_video_panel.panel_html()
    assert "local preview" in settings_catalog.HOST_CONTROLS["picture_enhancement"]["description"]


def test_enhancement_filters_join_the_real_cast_filter_chain():
    session = object.__new__(streamer.Session)
    filters = tuple(picture._ENHANCEMENT_FILTERS[key]
                    for key in picture.ENHANCEMENT_PRESETS["restore"])
    args = session._filter_args(False, None, True, 1.0, picture_enhancement_filters=filters)
    chain = args[args.index("-vf") + 1]
    assert chain == ",".join(filters)
    assert all(name in chain for name in ("hqdn3d", "deband", "unsharp"))


def test_transcoder_rejects_untrusted_filter_text_before_touching_a_session():
    session = object.__new__(streamer.Session)
    with pytest.raises(streamer.StreamPreparationError, match="plan is invalid"):
        session.start_transcode(
            None, 0, device="receiver", quality="balanced", audio_profile="original",
            subs_file=None, burn_subs=False, title="film",
            picture_enhancement_filters=("unsharp=5:5:9;format=yuv444p",),
        )


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg not installed")
def test_cast_filter_chain_runs_real_ffmpeg_synthetic_frames():
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    session = object.__new__(streamer.Session)
    filters = tuple(picture._ENHANCEMENT_FILTERS[key]
                    for key in picture.ENHANCEMENT_PRESETS["restore"])
    args = session._filter_args(False, None, True, 1.0, picture_enhancement_filters=filters)
    subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-filter_threads", "1", "-f", "lavfi", "-i",
                    "testsrc2=size=128x96:rate=24", *args, "-frames:v", "4",
                    "-an", "-f", "null", "-"],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, timeout=8, check=True)
