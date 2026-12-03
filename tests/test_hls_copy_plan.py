from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import hls_copy_plan as plan  # noqa: E402


def media(**kw):
    base = dict(vcodec="h264", vprofile="High", vlevel=41, pix_fmt="yuv420p", width=1920, height=1080, fps=24.0, browser_source=None)
    return SimpleNamespace(**{**base, **kw})


def test_plain_h264_is_copied():
    assert plan.video_copy_reason(media()) == ""


def test_every_unsafe_case_re_encodes_with_a_reason():
    cases = [({"vcodec": "hevc"}, "H.264"), ({"vprofile": "High 10"}, "profile"),
             ({"pix_fmt": "yuv420p10le"}, "8-bit"), ({"height": 2160}, "1080p"),
             ({"fps": 60.0}, "frame rate"), ({"height": 0}, "1080p"), ({"vlevel": 51}, "level"), ({"vlevel": 0}, "level"),
             ({"width": 2560}, "wider"),
             ({"browser_source": object()}, "browser")]
    for override, word in cases:
        assert word in plan.video_copy_reason(media(**override)), override
    for kw, word in (({"speed": 1.25}, "speed"), ({"rotation": 90}, "rotation"),
                     ({"burn_subtitles": True}, "subtitles"), ({"picture_adjusted": True}, "picture"),
                     ({"hdr": True}, "HDR"), ({"aspect_changed": True}, "aspect"), ({"offset_seconds": 90.0}, "offset")):
        assert word in plan.video_copy_reason(media(), **kw), kw


def test_copy_args_never_carry_an_encoder_or_filter():
    args = plan.video_copy_args()
    assert args[:2] == ["-c:v", "copy"] and "libx264" not in args and "-vf" not in args


def test_streamer_wires_the_copy_branch_behind_the_opt_in():
    text = (Path(__file__).resolve().parents[1] / "src" / "streamer.py").read_text(encoding="utf-8")
    assert 'os.environ.get("SMOOTHCAST_HLS_COPY") == "1"' in text
    assert "hls_copy_plan.video_copy_args()" in text and "video_plan.empty" in text
