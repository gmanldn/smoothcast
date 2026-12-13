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
