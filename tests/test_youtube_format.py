"""The YouTube download asks for a film that exists, and hands yt-dlp a JavaScript runtime (#10696)."""
from pathlib import Path
import sys
from unittest import mock

import pytest

import link_acquisition as links
import link_worker_stand_in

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
    """Over parts that not every Cast device plays. Sharper H.264 parts come before it (#10720)."""
    ready = video("18", 360, "avc1.42001E", sound="mp4a.40.2")
    assert chosen([OPUS, VP9, ready]) == "18" == chosen([AAC, OPUS, VP9, UHD, ready])
    assert chosen([AAC, H264, ready]) == "137+140"
    assert chosen([AAC, H264, ready], links.YOUTUBE_READY) == "18"


def test_ready_fallback_does_not_select_a_combined_4k_video():
    ready = video("18", 360, "avc1.42001E", sound="mp4a.40.2")
    large = video("99", 2160, "avc1.640028", sound="mp4a.40.2")
    assert chosen([large, ready], links.YOUTUBE_READY) == "18"
    assert chosen([large, ready]) == "18"


def download(monkeypatch, folder, outcomes, cancelled=lambda: False, **options):
    """``acquire`` with a worker that plays ``outcomes`` in turn; what was asked for, and the film."""
    provider, asked = links.CommandProvider(("youtube",)), []
    provider.launcher, provider.tools["youtube"], provider.probe = "/t/sandbox", "/t/yt-dlp", "/t/ffprobe"
    monkeypatch.setattr(provider, "_isolation_verified", lambda kind: True)
    monkeypatch.setattr(provider, "_verify_media", lambda *args: None)

    def fake_run(tool, args, directory, cancelled, progress, deadline, watch=None, needed=0,
                 retune=None, started=None, peers=None):
        asked.append((args[args.index("--format") + 1], int(args[args.index("--max-filesize") + 1]),
                      sorted(path.name for path in directory.iterdir())))
        outcome = outcomes[len(asked) - 1]
        for name, size in outcome.get("files", {}).items():
            (directory / name).write_bytes(bytes(size))
        if "error" in outcome:
            raise links.LinkError(outcome["error"], "failed")
    link_worker_stand_in.install(monkeypatch, provider, fake_run)
    try:
        film = provider.acquire(links.parse_link("https://youtu.be/abcdefghijk"), folder, lambda stage: None,
                                lambda *args: None, cancelled, **options)
    except links.LinkError as failed:
        return asked, failed.status
    return asked, film.name


@pytest.mark.parametrize("first", [
    {"error": 502, "files": {"film.f137.mp4": 9, "film.f140.m4a": 3, "film.temp.mp4": 4}},  # joining failed
    {"files": {"film.f137.mp4": 9, "film.f140.m4a": 3}},  # no FFmpeg: yt-dlp leaves both parts
    {"files": {}},  # a part was larger than its share, which yt-dlp does not report as a failure
    {"error": 507, "files": {"film.f137.mp4.part": 9}}, {"files": {"film.mp4": 51}},  # no room, or over the limit
])
def test_the_ready_made_file_is_fetched_when_joining_is_not_possible(monkeypatch, tmp_path, first):
    asked, film = download(monkeypatch, tmp_path, [first, {"files": {"film.mp4": 8}}], byte_cap=50)
    assert film == "film.mp4" and (tmp_path / film).stat().st_size == 8
    assert [(choice, left) for choice, _, left in asked] == [(links.YOUTUBE_FORMAT, []), (links.YOUTUBE_READY, [])]


def test_a_joined_film_needs_twice_the_space(monkeypatch, tmp_path):
    monkeypatch.setattr(links, "_spare_bytes", lambda folder: 1000)
    asked, film = download(monkeypatch, tmp_path, [{"error": 502}, {"error": 502}])
    assert film == 502 and [largest for _, largest, _ in asked] == [500, 1000]


@pytest.mark.parametrize("status", [409, 503, 504])
def test_a_cancelled_or_late_download_is_not_started_again(monkeypatch, tmp_path, status):
    assert download(monkeypatch, tmp_path, [{"error": status}]) == ([(links.YOUTUBE_FORMAT, mock.ANY, [])], status)
    asked, failed = download(monkeypatch, tmp_path, [{"error": 502}], cancelled=lambda: True)
    assert failed == 502 and len(asked) == 1


def test_a_sharp_film_is_fetched_once(monkeypatch, tmp_path):
    asked, film = download(monkeypatch, tmp_path, [{"files": {"film.mp4": 8}}])
    assert film == "film.mp4" and len(asked) == 1


def test_only_our_own_yt_dlp_is_given_quickjs(monkeypatch, tmp_path):
    quickjs = tmp_path / "qjs"
    monkeypatch.setattr(links, "_QUICKJS", quickjs)
    ours = str(Path(sys.executable).parent / "yt-dlp")
    assert links._js_runtime(ours) == []  # not installed
    quickjs.write_text("")
    assert links._js_runtime(ours) == ["--js-runtimes", f"quickjs:{quickjs}"]
    assert links._js_runtime("/somewhere/else/yt-dlp") == []  # may be too old to know the option


def test_privacy_reset_failure_never_retries_or_delivers(monkeypatch, tmp_path):
    checked = []
    def refuse(path):
        checked.append(path.name)
        return False
    monkeypatch.setattr(links.frozen_runtime, "keep_inherited_access", refuse)
    asked, result = download(monkeypatch, tmp_path, [{"files": {"film.mp4": 8}}])
    assert result == 422 and len(asked) == 1 and checked == ["film.mp4"]


def test_ready_fallback_also_requires_private_permissions(monkeypatch, tmp_path):
    checked = []
    def accept(path):
        checked.append(path.name)
        return True
    monkeypatch.setattr(links.frozen_runtime, "keep_inherited_access", accept)
    asked, film = download(monkeypatch, tmp_path, [{"error": 502}, {"files": {"ready.mp4": 8}}])
    assert film == "ready.mp4" and len(asked) == 2 and checked == ["ready.mp4"]
