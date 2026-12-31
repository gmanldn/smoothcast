"""Decoded-media contract for the browser-screen conversion path."""
# pytest-lane: heavy
import hashlib
import json
import shutil
import subprocess
from fractions import Fraction

import pytest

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


def test_only_files_without_a_list_of_their_pictures_are_looked_at_first(tmp_path):
    assert portal_media.run_in("no such program", str(tmp_path / "film.mkv"), 60) == 0
    assert portal_media.run_in("no such program", str(tmp_path / "film.ts"), 0) == 0
    assert portal_media.run_in(str(tmp_path / "missing"), str(tmp_path / "film.ts"), 60) == 3.0
