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


def _transcode_args(tmp_path, monkeypatch, *, env, **media_kw):
    """Drive the real Session.start_transcode with FFmpeg faked; return the ffmpeg argv."""
    from unittest import mock
    import streamer
    if env is None:
        monkeypatch.delenv("SMOOTHCAST_HLS_COPY", raising=False)
    else:
        monkeypatch.setenv("SMOOTHCAST_HLS_COPY", env)
    source = tmp_path / "film.mkv"
    source.write_bytes(b"fixture")
    fields = dict(path=source, duration=60, vcodec="h264", acodec="aac", pix_fmt="yuv420p",
                  width=1280, height=720, fps=24, vprofile="High", vlevel=41)
    info = streamer.MediaInfo(**{**fields, **media_kw})
    session = streamer.Session()
    proc = mock.MagicMock(pid=4321)
    proc.poll.return_value = None
    with mock.patch.object(streamer, "ROOT", tmp_path), \
         mock.patch.object(streamer, "FFMPEG_LOG", tmp_path / "ffmpeg.log"), \
         mock.patch.object(streamer, "PROGRESS_FILE", tmp_path / "progress.log"), \
         mock.patch.object(streamer, "host_ip", return_value="192.168.1.9"), \
         mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
         mock.patch.object(session, "_start_server"), \
         mock.patch.object(session, "_wait_for_segments", return_value=True), \
         mock.patch.object(streamer, "_save_session"), \
         mock.patch.object(streamer.time, "sleep"), \
         mock.patch.object(session, "_await_receiver"), \
         mock.patch.object(streamer.subprocess, "Popen", return_value=proc) as popen:
        session.start_transcode(info, 0.0, device="TV", quality="balanced",
                                audio_profile="original", subs_file=None, burn_subs=False,
                                title="Film")
    return popen.call_args_list[0].args[0], session


def test_streamer_copies_plain_h264_only_behind_the_opt_in(tmp_path, monkeypatch):
    off, session = _transcode_args(tmp_path, monkeypatch, env=None)
    assert "copy" not in off and session.video_copied is False
    on, session = _transcode_args(tmp_path, monkeypatch, env="1")
    assert on[on.index("-c:v") + 1] == "copy" and session.video_copied is True
    assert "libx264" not in on and "-vf" not in on
    unsafe, session = _transcode_args(tmp_path, monkeypatch, env="1", vcodec="hevc")
    assert "copy" not in unsafe and session.video_copied is False
