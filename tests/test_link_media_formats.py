"""The last check of a finished download, with the real FFprobe on files made here (#10886)."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import link_acquisition as links

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is not installed")
NOT_MEDIA = "The acquired file has no readable audio or video stream."
PICTURE, SOUND = ("-f", "lavfi", "-i", "testsrc2=size={}:rate=25:duration=1"), ("-f", "lavfi", "-i", "sine=duration=1")
H264, VP9 = ("-c:v", "libx264", "-preset", "ultrafast"), ("-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8")
JOINED = {  # file: how picture and sound are stored, as yt-dlp joins them
    "sharp.mp4": ("1920x1080", *H264, "-c:a", "aac"), "sharp.mkv": ("1920x1080", *H264, "-c:a", "libopus"),
    "sharp.webm": ("1920x1080", *VP9, "-c:a", "libopus"), "small.mov": ("320x180", *H264, "-c:a", "aac"),
    "small.m4v": ("320x180", *H264, "-c:a", "aac"), "small.avi": ("320x180", "-c:v", "mpeg4", "-c:a", "mp3"),
    "small.ts": ("320x180", *H264, "-c:a", "aac"),
}
# What YouTube's ready-made streams are called when no FFmpeg repacked them.
RENAMED = {"stream.mp4": "small.ts"}


def make(path: Path, *args: str) -> Path:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", *args, str(path)], check=True, timeout=120)
    return path


@pytest.fixture
def check(tmp_path):
    """What the app says of a file: nothing when it is good. The worker is a plain start of the program."""
    launcher = tmp_path / "launcher"
    launcher.write_text('#!/bin/sh\nexec "$@"\n', encoding="ascii")
    launcher.chmod(0o755)
    provider = links.CommandProvider(launcher=str(launcher))
    provider.probe = shutil.which("ffprobe")
    folder = tmp_path / "job"
    folder.mkdir()

    def says(path: Path) -> str:
        try:
            provider._verify_media(path, folder, lambda: False)
        except links.LinkError as refused:
            assert refused.status == 422
            return str(refused)
        return ""
    says.folder = folder
    return says


@pytest.mark.parametrize("name", [*JOINED, *RENAMED])
def test_picture_and_sound_pass(check, name):
    size, *how = JOINED[RENAMED.get(name, name)]
    made = make(check.folder / RENAMED.get(name, name), *(word.format(size) for word in PICTURE), *SOUND, *how)
    assert check(made.rename(check.folder / name)) == ""


@pytest.mark.parametrize("suffix", sorted(links.MEDIA_SUFFIXES - {Path(name).suffix for name in JOINED}))
def test_sound_alone_passes(check, suffix):
    assert check(make(check.folder / f"song{suffix}", *SOUND)) == ""


def test_every_kind_of_file_the_app_keeps_is_tried_here():
    assert {Path(name).suffix for name in JOINED} < links.MEDIA_SUFFIXES


@pytest.mark.parametrize("text", [
    "ffconcat version 1.0\nfile film.mp4\n",
    "#EXTM3U\n#EXT-X-TARGETDURATION:9\n#EXTINF:1,\nfilm.ts\n#EXT-X-ENDLIST\n",
    "1\n00:00:00,000 --> 00:00:01,000\nOnly words.\n", "Only words.\n" * 200, ""])
def test_a_text_is_no_film_even_beside_the_film_it_names(check, text):
    film = make(check.folder / "film.mp4", *(word.format("320x180") for word in PICTURE), *H264)
    make(check.folder / "film.ts", "-i", str(film), "-c", "copy")
    assert check(film) == "" == check(check.folder / "film.ts")
    (check.folder / "list.mp4").write_text(text, encoding="ascii")
    assert check(check.folder / "list.mp4") == NOT_MEDIA


def test_a_still_picture_is_no_film(check):
    picture = make(check.folder / "cover.png", *(word.format("320x180") for word in PICTURE), "-frames:v", "1")
    assert check(picture.rename(check.folder / "cover.mp4")) == NOT_MEDIA


def test_a_film_cut_short_gets_a_plain_answer(check):
    film = make(check.folder / "film.mp4", *(word.format("320x180") for word in PICTURE), *H264)
    film.write_bytes(film.read_bytes()[:2000])
    assert check(film) == NOT_MEDIA
