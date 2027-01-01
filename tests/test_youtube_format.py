"""The YouTube download asks for a film that exists, and hands yt-dlp a JavaScript runtime (#10696)."""
from pathlib import Path
import sys

import pytest

import link_acquisition as links

yt_dlp = pytest.importorskip("yt_dlp")


def video(ident, height, codec, ext="mp4", sound="none"):
    return {"format_id": ident, "height": height, "vcodec": codec, "acodec": sound, "ext": ext}


AAC = {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "ext": "m4a"}
OPUS = {"format_id": "251", "vcodec": "none", "acodec": "opus", "ext": "webm"}
H264, VP9 = video("137", 1080, "avc1.640028"), video("248", 1080, "vp9", "webm")
UHD = video("313", 2160, "vp9", "webm")


def chosen(formats, selector=links.YOUTUBE_FORMAT):
    """What yt-dlp itself would download; it only chooses, so nothing is contacted."""
    with yt_dlp.YoutubeDL({"quiet": True, "simulate": True, "format": selector, "noprogress": True}) as ydl:
        return ydl.process_ie_result({"id": "x", "title": "t", "extractor": "fixture", "formats": [
            {**row, "url": "https://media.invalid/x"} for row in formats]}, download=False)["format_id"]


def test_a_video_with_separate_picture_and_sound_can_be_downloaded():
    """The old choice found nothing there."""
    separate = [AAC, OPUS, H264, VP9, UHD]
    with pytest.raises(yt_dlp.utils.YoutubeDLError, match="Requested format is not available"):
        chosen(separate, "best[ext=mp4]/best")
    assert chosen(separate) == "137+140"  # what every Cast device plays, and no 4K
    assert chosen([OPUS, VP9, UHD]) == "248+251"


def test_a_ready_made_file_is_still_preferred():
    assert chosen([AAC, H264, video("18", 360, "avc1.42001E", sound="mp4a.40.2")]) == "18"


def test_only_our_own_yt_dlp_is_given_quickjs(monkeypatch, tmp_path):
    quickjs = tmp_path / "qjs"
    monkeypatch.setattr(links, "_QUICKJS", quickjs)
    ours = str(Path(sys.executable).parent / "yt-dlp")
    assert links._js_runtime(ours) == []  # not installed
    quickjs.write_text("")
    assert links._js_runtime(ours) == ["--js-runtimes", f"quickjs:{quickjs}"]
    assert links._js_runtime("/somewhere/else/yt-dlp") == []  # may be too old to know the option
