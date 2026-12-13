"""FFmpeg capability probes for picture enhancement (#6380).

Split from ``picture_adjustments`` so that module stays a pure core module (no
process spawning at import or call time). These run a bounded synthetic graph and
must be called off-thread; they never open user media or a receiver.
"""
from __future__ import annotations

import subprocess

from picture_adjustments import ENHANCEMENT_PRESETS, _ENHANCEMENT_FILTERS, EnhancementPlan, GpuStatus


def enhancement_plan(preset: object, ffmpeg: str | None) -> EnhancementPlan:
    """Probe the exact selected graph off-thread, before committing to conversion.

    Never opens user media, starts a receiver or treats a listed filter as proof.
    A smoke pass is not a guarantee for arbitrary pixel formats or hardware.
    Call only for an explicit requested preset, not for UI polling.
    """
    if not isinstance(preset, str) or preset not in ENHANCEMENT_PRESETS:
        return EnhancementPlan(reason="Unknown picture enhancement preset")
    if preset == "off":
        return EnhancementPlan()
    if not ffmpeg:
        return EnhancementPlan(reason="FFmpeg unavailable; enhancement bypassed")
    chain = tuple(_ENHANCEMENT_FILTERS[name] for name in ENHANCEMENT_PRESETS[preset])
    try:
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-filter_threads", "1",
             "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=24", "-frames:v", "4",
             "-vf", ",".join(chain), "-an", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return EnhancementPlan(reason="Enhancement capability check failed; bypassed")
    if result.returncode:
        return EnhancementPlan(reason="Enhancement graph unsupported; bypassed")
    return EnhancementPlan(filters=chain)


def gpu_enhancement_status(ffmpeg: str | None) -> GpuStatus:
    """Initialise one bounded Vulkan libplacebo graph on a synthetic source (#6380).

    Optional and never a dependency: a build without libplacebo or a usable Vulkan
    device reports unavailable and callers keep the CPU graph. Off-thread only; never
    opens user media or a receiver, and never downloads anything.
    """
    if not ffmpeg:
        return GpuStatus(reason="FFmpeg unavailable; using CPU enhancement")
    try:
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
             "-init_hw_device", "vulkan=gpu", "-filter_hw_device", "gpu",
             "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=24", "-frames:v", "2",
             "-vf", "format=yuv420p,hwupload,libplacebo=w=160:h=120,hwdownload,format=yuv420p",
             "-an", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=8, check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return GpuStatus(reason="GPU capability check failed; using CPU enhancement")
    if result.returncode:
        return GpuStatus(reason="GPU enhancement unavailable; using CPU enhancement")
    return GpuStatus(available=True)
