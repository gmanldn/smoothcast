"""Real-FFmpeg oracle for burned-in subtitle timing (#5134, builds on #113 delay shifts).

A 4 s, 10 fps black clip carries one cue (1.0 s to 2.0 s). The exact setpts shifts
SmoothCast wraps around ``subtitles`` must move the first lit frame by the user
delay, with and without a ``-ss`` seek. Decoded frames are the oracle; the
tolerance is one frame, so nothing depends on host speed. Skipped when ffmpeg
or its ``subtitles`` filter is missing.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import subtitle_delay

FPS = 10
W, H = 160, 90
CUE_START, CUE_END = 1.0, 2.0
SRT = "1\n00:00:01,000 --> 00:00:02,000\nWWWWWWWWWW\n"


def _ffmpeg_ready() -> str:
    """Empty when usable, else the skip reason (needs ``subtitles`` and ``-fps_mode``, ffmpeg 5.1+)."""
    if not shutil.which("ffmpeg"):
        return "ffmpeg is not installed"
    try:
        filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True,
                                 text=True, timeout=30).stdout
        if " subtitles " not in filters:
            return "this ffmpeg has no subtitles filter (libass)"
        probe = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
             "color=c=black:s=16x16:r=5:d=0.4", "-fps_mode", "passthrough", "-f", "null", "-"],
            capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "ffmpeg could not be probed"
    return "" if probe.returncode == 0 else "this ffmpeg lacks -fps_mode (needs 5.1 or newer)"


_SKIP_REASON = _ffmpeg_ready()
pytestmark = pytest.mark.skipif(bool(_SKIP_REASON), reason=_SKIP_REASON or "ffmpeg ready")


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    root = tmp_path_factory.mktemp("subdelay")
    (root / "cue.srt").write_text(SRT)
    out = root / "black.mkv"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         f"color=c=black:s={W}x{H}:r={FPS}:d=4", "-c:v", "libx264", "-y", str(out)],
        check=True, capture_output=True, timeout=60)
    return root, out


def _lit_frames(root: Path, clip_path: Path, *, offset: float, delay_ms: int) -> list[int]:
    shift = subtitle_delay.filter_shift(offset, delay_ms)
    sub = "subtitles=filename=cue.srt"
    chain = ",".join([shift[0], sub, shift[1]] if shift else [sub])
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if offset:
        command += ["-ss", f"{offset:g}"]
    command += ["-i", str(clip_path), "-vf", chain + ",format=gray", "-fps_mode", "passthrough",
                "-f", "rawvideo", "-"]
    data = subprocess.run(command, check=True, capture_output=True, timeout=60, cwd=root).stdout
    size = W * H
    frames = [data[i:i + size] for i in range(0, len(data) - size + 1, size)]
    return [n for n, frame in enumerate(frames) if max(frame) > 128]


@pytest.mark.parametrize("offset, delay_ms", [(0.0, 0), (0.0, 500), (0.0, -500),
                                              (0.5, 0), (0.5, 300)])
def test_burned_cue_appears_at_source_time_plus_user_delay(clip, offset, delay_ms):
    root, clip_path = clip
    lit = _lit_frames(root, clip_path, offset=offset, delay_ms=delay_ms)
    assert lit, "the cue was never drawn"
    first, last = lit[0] / FPS + offset, (lit[-1] + 1) / FPS + offset  # source seconds
    tolerance = 1.5 / FPS
    assert abs(first - (CUE_START + delay_ms / 1000)) <= tolerance
    assert abs(last - (CUE_END + delay_ms / 1000)) <= tolerance
