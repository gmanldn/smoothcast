"""Capability-gated picture enhancement policy; no user media or receiver."""
from __future__ import annotations

import shutil
import subprocess
from unittest.mock import patch

import pytest

import picture_adjustments as picture


@pytest.mark.parametrize("preset", ["off", None, True, [], "sharpen;evil"])
def test_neutral_or_invalid_never_spawns(preset):
    with patch.object(picture.subprocess, "run") as run:
        plan = picture.enhancement_plan(preset, "ffmpeg")
    assert not plan.filters
    assert bool(plan.reason) == (preset != "off")
    run.assert_not_called()


def test_missing_binary_never_spawns():
    with patch.object(picture.subprocess, "run") as run:
        plan = picture.enhancement_plan("restore", None)
    assert not plan.filters and plan.reason
    run.assert_not_called()


@pytest.mark.parametrize("preset,names", [
    ("sharpen", ["unsharp"]), ("denoise", ["hqdn3d"]), ("deband", ["deband"]),
    ("restore", ["hqdn3d", "deband", "unsharp"]),
])
def test_exact_bounded_graph_is_probed(preset, names):
    with patch.object(picture.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
        plan = picture.enhancement_plan(preset, "/selected/ffmpeg")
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
    with patch.object(picture.subprocess, "run", side_effect=failure):
        plan = picture.enhancement_plan("restore", "ffmpeg")
    assert not plan.filters and plan.reason


def test_graph_rejection_does_not_partially_apply():
    with patch.object(picture.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
        plan = picture.enhancement_plan("restore", "ffmpeg")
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
    plan = picture.enhancement_plan(preset, ffmpeg)
    assert plan.filters, plan.reason
    assert not plan.reason
    assert len(plan.filters) == len(picture.ENHANCEMENT_PRESETS[preset])


# GPU (libplacebo) capability: optional, never a dependency, CPU graph stays the fallback (#6380).
def test_gpu_probe_without_binary_never_spawns():
    with patch.object(picture.subprocess, "run") as run:
        status = picture.gpu_enhancement_status(None)
    assert not status.available and status.reason
    run.assert_not_called()


def test_gpu_probe_initialises_exactly_one_bounded_vulkan_libplacebo_graph():
    with patch.object(picture.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
        status = picture.gpu_enhancement_status("/selected/ffmpeg")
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
    with patch.object(picture.subprocess, "run", **kwargs):
        status = picture.gpu_enhancement_status("ffmpeg")
    assert not status.available and "CPU" in status.reason


def test_gpu_probe_is_independent_of_the_cpu_plan():
    with patch.object(picture.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
        assert not picture.gpu_enhancement_status("ffmpeg").available
    with patch.object(picture.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
        assert picture.enhancement_plan("restore", "ffmpeg").filters


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_ffmpeg_gpu_probe_answers_without_raising():
    status = picture.gpu_enhancement_status(shutil.which("ffmpeg"))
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
