"""What the product's software transcode actually emits for real files (#9203).

Each corpus file goes through the product's own cast path and
``Session.start_transcode``. The HLS output is inspected at the last step before
the receiver is told to load it, and the load is then refused: no receiver and
no HTTP server are involved.
"""
from __future__ import annotations

import json
from pathlib import Path
from runpy import run_path
import subprocess
import time
from unittest import mock

import pytest

import media_corpus as corpus

media_corpus = corpus.media_corpus  # the fixture
ROOT = Path(__file__).resolve().parents[1]

pytestmark = [pytest.mark.integration, pytest.mark.timeout(600)]



@pytest.fixture(autouse=True)
def _name_the_system(record_property):
    """A conformance result only counts for the system it ran on, so the report names it."""
    record_property("system", corpus.corpus_maker.system())


VIDEO_FILES = (
    "h264_high40_1080p30_aac.mp4", "h264_high42_1080p60_aac.mkv",
    "hevc_main10_2160p24_hdr10_eac3.mkv", "hevc_main_1080p30_ac3.mp4",
    "vp9_1080p30_opus.webm", "av1_1080p30_opus.mkv", "mpeg2_576i25_mp2.ts",
    "h264_vfr.mkv", "h264_rotated_720x405.mov", "h264_multitrack_text_subs.mkv",
    "h264_dvd_bitmap_subs.mkv",
)
AUDIO_FILES = ("flac_stereo.flac", "mp3_stereo.mp3")
H264_PROFILES = {"Constrained Baseline", "Baseline", "Main", "High"}
SEGMENTS = 3


def _ffprobe(path: Path, *arguments: str) -> dict:
    done = subprocess.run(["ffprobe", "-v", "error", "-of", "json", *arguments, str(path)],
                          capture_output=True, text=True, timeout=60, check=True)
    return json.loads(done.stdout)


def _listed(playlist: Path) -> list[tuple[float, str]]:
    """``(duration, file name)`` for every segment the playlist names."""
    lines = playlist.read_text("utf-8").splitlines()
    assert lines[0] == "#EXTM3U", lines[:3]
    return [(float(line.split(":", 1)[1].rstrip(",").split(",")[0]), Path(lines[at + 1]).name)
            for at, line in enumerate(lines) if line.startswith("#EXTINF:")]


def _collect(session, url: str, out: Path) -> dict:
    """Copy the playlist and its first segments while the encoder's files exist."""
    import streamer

    playlist = streamer.ROOT / url.rsplit("/", 1)[1]
    end = time.monotonic() + 30
    while len(_listed(playlist)) < SEGMENTS and session.ffmpeg.poll() is None and time.monotonic() < end:
        time.sleep(0.2)
    listed = _listed(playlist)[:SEGMENTS]
    generation = playlist.name.removeprefix("movie-").split(".")[0].removesuffix("-fmp4")
    init = b""
    if listed and listed[0][1].endswith(".m4s"):
        init = (streamer.ROOT / f"init-{generation}.mp4").read_bytes()
        assert init, "fMP4 output without an init segment"
    segments = []
    for duration, name in listed:
        copy = out / name
        copy.write_bytes(init + (streamer.ROOT / name).read_bytes())
        segments.append((duration, copy))
    return {"generation": generation, "segments": segments}


def _transcode(media_corpus, name: str, out: Path) -> dict:
    entry = {item["name"]: item for item in media_corpus["files"]}[name]
    assert entry["generated"], f"{name} was not generated: {entry.get('reason')}"
    matrix = run_path(str(ROOT / "scripts" / "ci" / "render_playback_matrix.py"))
    output, encoders = {}, []
    with matrix["_private_runtime"](launch=True):
        import config_defaults
        import streamer

        def serve_nothing(session, *_args, **_kwargs):
            encoders.append(session.ffmpeg)

            def before_load(url):
                output.update(_collect(session, url, out))
                return False

            session.on_receiver_load = before_load

        config = {**config_defaults.DEFAULTS, "quality_auto": False}
        try:
            with mock.patch.object(streamer.Session, "_start_server", serve_nothing):
                refusal, _media = matrix["_decide"](media_corpus["directory"] / name, "", config, set())
        finally:
            for process in encoders:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=10)
    assert output, f"{name} could not be transcoded: {refusal}"
    return output


def _check_timeline(output: dict) -> None:
    assert len(output["segments"]) == SEGMENTS
    for duration, segment in output["segments"]:
        assert output["generation"] in segment.name
        assert 1.5 <= duration <= 4, (segment.name, duration)


def _check_audio(streams: list[dict]) -> None:
    audio, = [s for s in streams if s["codec_type"] == "audio"]
    assert (audio["codec_name"], audio["channels"]) == ("aac", 2)


@pytest.mark.parametrize("name", VIDEO_FILES)
def test_video_transcode_output_conforms(media_corpus, name, tmp_path):
    output = _transcode(media_corpus, name, tmp_path)
    _check_timeline(output)
    for _duration, segment in output["segments"]:
        streams = _ffprobe(segment, "-show_streams")["streams"]
        video, = [s for s in streams if s["codec_type"] == "video"]
        assert video["codec_name"] == "h264"
        assert video["profile"] in H264_PROFILES
        assert 0 < video["level"] <= 41
        assert video["pix_fmt"] == "yuv420p"
        # layout-limit: decoded video frame height, not page layout; 1080 is the #9203 Cast ceiling, no slack
        assert 0 < video["height"] <= 1080
        _check_audio(streams)
        first = _ffprobe(segment, "-select_streams", "v", "-read_intervals", "%+#1",
                         "-show_entries", "packet=flags")["packets"][0]
        assert "K" in first["flags"], f"{segment.name} does not start with a keyframe"
        if name.startswith("hevc_main10"):
            assert (video.get("color_primaries"), video.get("color_transfer"),
                    video.get("color_space")) == ("bt709", "bt709", "bt709")


@pytest.mark.parametrize("name", AUDIO_FILES)
def test_audio_transcode_output_conforms(media_corpus, name, tmp_path):
    output = _transcode(media_corpus, name, tmp_path)
    _check_timeline(output)
    for _duration, segment in output["segments"]:
        streams = _ffprobe(segment, "-show_streams")["streams"]
        assert not [s for s in streams if s["codec_type"] == "video"]
        _check_audio(streams)
