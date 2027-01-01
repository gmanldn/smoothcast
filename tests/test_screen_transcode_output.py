"""Decoded-media contract for the browser-screen conversion path."""
# pytest-lane: heavy
import hashlib
import io
import json
import shutil
import subprocess
from fractions import Fraction
from types import SimpleNamespace

import pytest
from test_film_subtitles import films, ready  # noqa: F401 - the fixture
from test_tv_apps_subtitles import pgs, vobsub

import portal_local_rendition
import portal_media


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg and FFprobe")
@pytest.mark.parametrize("width,height,expected_width,expected_height", [
    (161, 91, 160, 90),
    (91, 161, 90, 160),
    (160, 91, 160, 92),
    (160, 90, 160, 90),
    (1281, 721, 1280, 720),
    (1279, 719, 1278, 718),
    (1440, 810, 1280, 720),
    (3840, 2160, 1280, 720),
])
def test_fragmented_mp4_decodes_odd_and_even_sources(tmp_path, width, height,
                                                       expected_width, expected_height):
    source = tmp_path / "source.mkv"
    output = tmp_path / "stream.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        f"testsrc=size={width}x{height}:rate=25,format=yuv444p",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        # Lossless and quick: FFV1 spent 16 s of CPU on the 4K source, so a busy host ran out of time (#10545).
        "-t", "0.8", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-threads:v", "1",
        "-c:a", "pcm_s16le", str(source),
    ], check=True, capture_output=True, timeout=30)
    original = hashlib.sha256(source.read_bytes()).digest()
    result = subprocess.run(portal_media.ffmpeg_command("ffmpeg", str(source), "video", 0),
                            capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout[4:8] == b"ftyp" and b"moof" in result.stdout
    output.write_bytes(result.stdout)
    facts = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format",
        "-of", "json", str(output),
    ], timeout=20))
    video, audio = facts["streams"]
    assert (video["codec_name"], video["pix_fmt"]) == ("h264", "yuv420p")
    assert (video["width"], video["height"]) == (expected_width, expected_height)
    assert int(video["nb_read_frames"]) == 20
    sar = Fraction(video["sample_aspect_ratio"].replace(":", "/"))
    assert float(Fraction(video["width"], video["height"]) * sar) == pytest.approx(width / height, rel=0.01)
    assert audio["codec_name"] == "aac" and int(audio["nb_read_frames"]) > 0
    assert 0.8 <= float(facts["format"]["duration"]) < 1.1
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(output),
                    "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                   check=True, capture_output=True, timeout=20)
    assert hashlib.sha256(source.read_bytes()).digest() == original


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg and FFprobe")
def test_the_picture_starts_with_the_sound_and_comes_in_short_pieces(tmp_path):
    source, output = tmp_path / "source.mkv", tmp_path / "stream.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10", "-f", "lavfi", "-i", "sine",
                    "-t", "5", "-c:v", "mpeg4", "-c:a", "ac3", str(source)], check=True, capture_output=True, timeout=30)
    output.write_bytes(subprocess.run(portal_media.ffmpeg_command("ffmpeg", str(source), "video", 1), check=True,
                                      capture_output=True, timeout=30).stdout)
    starts = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=start_time", "-of", "csv=p=0", str(output)],
                                     timeout=20).split()
    assert [float(at) for at in starts] == pytest.approx([0, 0], abs=0.03)     # two frames late, 0.2 s here, before
    assert output.read_bytes().count(b"moof") >= 4                             # a screen need not wait for the whole ten seconds


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg and FFprobe")
@pytest.mark.parametrize("start", [0.7, 5.5, 7.9])
def test_a_broadcast_starts_at_the_moment_asked_for(tmp_path, start):
    """Each frame is as bright as its number; a whole picture comes only every five seconds."""
    source, output = tmp_path / "source.ts", tmp_path / "stream.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "nullsrc=s=64x64:r=10,geq=lum='40+2*N':cb=128:cr=128",
                    "-f", "lavfi", "-i", "sine", "-t", "8", "-c:v", "libx264", "-g", "50", "-sc_threshold", "0", "-qp", "4",
                    "-c:a", "mp2", "-output_ts_offset", "3600", str(source)], check=True, capture_output=True, timeout=30)
    early = portal_media.run_in("ffmpeg", str(source), start)
    assert early <= start and (start < 5 or early == pytest.approx(start - 5 + 0.3, abs=0.4))      # no more than is needed
    output.write_bytes(subprocess.run(portal_media.ffmpeg_command("ffmpeg", str(source), "video", start, early), check=True,
                                      capture_output=True, timeout=30).stdout)
    first = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-frames:v", "1", "-vf", "extractplanes=y,scale=1:1",
                                     "-pix_fmt", "gray", "-f", "rawvideo", "-"], timeout=20)[0]
    assert first == pytest.approx(40 + 20 * start, abs=4)


def _ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, capture_output=True, timeout=30).stdout


def _shown(source, start, folder):
    """How bright each frame is that a screen gets when it asks for the film from *start* on: ten a second."""
    got = io.BytesIO()
    portal_media.serve_transcode(SimpleNamespace(wfile=got, headers={}), source, "video", start, "video/mp4", write_headers=lambda *_: None)
    (folder / "stream.mp4").write_bytes(got.getvalue())
    return _ffmpeg("-i", folder / "stream.mp4", "-vf", "extractplanes=y,scale=1:1", "-r", "10", "-pix_fmt", "gray", "-f", "rawvideo", "-")


@pytest.fixture(scope="module")
def broadcast(tmp_path_factory):
    """Ten seconds whose frame N is as bright as 40 + 2 N, by the clock of a channel long on the air."""
    folder = tmp_path_factory.mktemp("broadcast")
    _ffmpeg("-f", "lavfi", "-i", "nullsrc=s=64x64:r=10,geq=lum='40+2*N':cb=128:cr=128", "-f", "lavfi", "-i", "sine", "-t", "10",
            "-c:v", "libx264", "-g", "20", "-qp", "4", "-c:a", "mp2", "-output_ts_offset", "3600", folder / "one.ts")
    pgs(folder / "a.sup", 0, 2)
    vobsub(folder, "a", folder / "a.sup", {"en": 0})             # the same picture with its end, after four seconds
    _ffmpeg("-i", folder / "a.idx", "-c:s", "dvb_subtitle", "-s", "160x90", folder / "a.mkv")
    return folder


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg and FFprobe")
@pytest.mark.parametrize("start", [0, 5.5])
@pytest.mark.parametrize("first, zero", [("sound", 0.6), ("subtitle", 0.0)])
def test_what_begins_before_the_picture_does_not_move_a_broadcast(broadcast, tmp_path, first, zero, start):
    """The second soundtrack or the subtitles begin 0.6 s early. Sound is part of the film and moves its beginning, subtitles do not."""
    source = tmp_path / "film.ts"
    other = broadcast / ("one.ts" if first == "sound" else "a.mkv")
    _ffmpeg("-itsoffset", 0.6, "-i", broadcast / "one.ts", "-i", other, "-map", "0:v", "-map", "0:a", "-map", "1:a" if first == "sound" else "1:s",
            "-c", "copy", source)
    frames = _shown(source, start, tmp_path)
    for later in (1, 3):
        assert frames[later * 10] == pytest.approx(40 + 20 * (start + later - zero), abs=5)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg and FFprobe")
def test_play_locally_counts_a_broadcast_as_its_subtitles_are_counted(broadcast, tmp_path):
    source, target = tmp_path / "film.ts", tmp_path / "film.mp4"
    _ffmpeg("-itsoffset", 0.6, "-i", broadcast / "one.ts", "-i", broadcast / "one.ts", "-map", "0", "-map", "1:a", "-c", "copy", source)
    subprocess.run(portal_local_rendition.command("ffmpeg", source, target, "video", 8 * 1024**2), check=True, capture_output=True, timeout=30)
    frame = _ffmpeg("-ss", 5, "-i", target, "-frames:v", 1, "-vf", "extractplanes=y,scale=1:1", "-pix_fmt", "gray", "-f", "rawvideo", "-")[0]
    assert frame == pytest.approx(40 + 20 * (5 - 0.6), abs=5)         # the second soundtrack began the film


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg and FFprobe")
def test_a_recording_whose_clock_starts_again_plays_to_its_end(broadcast, tmp_path):
    (tmp_path / "film.ts").write_bytes(2 * (broadcast / "one.ts").read_bytes())
    frames = _shown(tmp_path / "film.ts", 5, tmp_path)
    assert len(frames) >= 145 and frames[100] == pytest.approx(40 + 20 * 5, abs=8)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg and FFprobe")
def test_subtitles_that_begin_before_the_film_keep_their_time(broadcast, tmp_path, films):  # noqa: F811 - the fixture
    film = tmp_path / "film.ts"
    _ffmpeg("-itsoffset", 0.6, "-i", broadcast / "one.ts", "-i", broadcast / "a.mkv", "-map", "0", "-map", "1:s", "-c", "copy", film)
    track = ready(lambda: films.tracks(film))[0]["id"]
    shown = json.loads(ready(lambda: films.pictures(film, track, "", 0)))["pictures"]
    assert [row[:2] for row in shown[:1]] == [[0, pytest.approx(3.4, abs=0.05)]]


def test_only_files_without_a_list_of_their_pictures_are_looked_at_first(tmp_path):
    assert portal_media.run_in("no such program", str(tmp_path / "film.mkv"), 60) == 0
    assert portal_media.run_in("no such program", str(tmp_path / "film.ts"), 0) == 0
    assert portal_media.run_in(str(tmp_path / "missing"), str(tmp_path / "film.ts"), 60) == 3.0
