"""Selected-track lossless local MP4 preparation, synthetic media only."""
import hashlib
import json
import shutil
import subprocess

import pytest

import portal_local_rendition as worker
from portal_local_route import Route


def test_profile_keys_separate_selected_tracks_and_transcode():
    digest = "a"*64
    first = Route("remux", 0, 1)
    second = Route("remux", 0, 2)
    silent = Route("remux", 0, None)
    keys = {worker.rendition_key(digest, "video", route=r)
            for r in (first, second, silent, None)}
    assert len(keys) == 4
    assert worker.rendition_key(digest, "video", route=first) == worker.rendition_key(digest, "video", route=first)
    assert worker.rendition_key("b"*64, "video", route=first) not in keys
    assert worker.rendition_key(digest, "video") == hashlib.sha256(
        f"local-mp4-v1:video:{digest}".encode("ascii")).hexdigest()


@pytest.mark.parametrize("kind,route", [
    ("video", Route("direct")), ("video", Route("remux", None, 1)),
    ("video", Route("remux", 1, 1)), ("video", Route("remux", True, 2)),
    ("video", Route("remux", -1, 2)), ("video", Route("remux", 65536, 2)),
    ("audio", Route("remux", 0, 1)), ("audio", Route("remux")),
])
def test_invalid_receipt_rejected(tmp_path, kind, route):
    with pytest.raises(ValueError):
        worker.rendition_key("a"*64, kind, route=route)
    with pytest.raises(ValueError):
        worker.command("ffmpeg", tmp_path/"input.mkv", tmp_path/"output.mp4",
                       kind, worker.MAX_BYTES, route=route)


@pytest.mark.parametrize("kind,route,maps", [
    ("video", Route("remux", 2, 5), ["0:2", "0:5"]),
    ("video", Route("remux", 2), ["0:2"]),
    ("audio", Route("remux", None, 5), ["0:5"]),
])
def test_exact_copy_mapping_and_restricted_io(tmp_path, kind, route, maps):
    args = worker.command("ffmpeg", tmp_path/"input.mkv", tmp_path/"output.mp4",
                          kind, worker.MAX_BYTES, route=route)
    assert [args[i+1] for i, arg in enumerate(args) if arg == "-map"] == maps
    assert args[args.index("-c")+1] == "copy"
    assert "-vf" not in args and "-c:v" not in args and "-c:a" not in args
    assert args[args.index("-protocol_whitelist")+1] == "file"
    assert args[args.index("-movflags")+1] == "+faststart"
    assert "-n" in args and "-sn" in args and "-dn" in args


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
def test_selected_soundtrack_reencode_keeps_the_chosen_track(tmp_path):
    """Local track selection, proven on the decoded signal rather than intent (#5030)."""
    source = tmp_path/"dual.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=10", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000", "-f", "lavfi", "-i",
                    "sine=frequency=880:sample_rate=44100", "-t", "2",
                    "-map", "0:v", "-map", "1:a", "-map", "2:a",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(source)], check=True, timeout=30)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    jobs = tmp_path/"jobs"
    jobs.mkdir()
    out = worker.prepare(source, jobs, "video", worker._generation(source),
                         max_bytes=8*1024**2, timeout=30, route=Route("transcode", 0, 2))
    streams = probe(out)["streams"]
    audio = [row for row in streams if row["codec_type"] == "audio"]
    assert len(audio) == 1
    assert int(audio[0]["sample_rate"]) == 44100        # the chosen track, not the first
    assert abs(float(probe(source)["format"]["duration"]) -
               float(probe(out)["format"]["duration"])) < .5
    assert out.read_bytes()[4:8] == b"ftyp"
    assert out.read_bytes().index(b"moov") < out.read_bytes().index(b"mdat")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def probe(path):
    result = subprocess.run(["ffprobe", "-v", "error", "-show_streams",
                             "-show_format", "-of", "json", str(path)],
                            check=True, capture_output=True, timeout=15)
    return json.loads(result.stdout)


def packet_hashes(path, stream):
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream,
                             "-show_packets", "-show_data_hash", "sha256",
                             "-show_entries", "packet=data_hash", "-of", "json", str(path)],
                            check=True, capture_output=True, timeout=15)
    return [p["data_hash"] for p in json.loads(result.stdout)["packets"]]


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
@pytest.mark.parametrize("kind,route,expected", [
    ("video", Route("remux", 0, 2), [("v:0", "v:0"), ("a:1", "a:0")]),
    ("audio", Route("remux", None, 2), [("a:1", "a:0")]),
])
def test_real_remux_preserves_selected_encoded_packets(tmp_path, kind, route, expected):
    source = tmp_path/"sample.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=10", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000", "-f", "lavfi", "-i",
                    "sine=frequency=880:sample_rate=48000", "-t", "2",
                    "-map", "0:v", "-map", "1:a", "-map", "2:a",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(source)], check=True, timeout=30)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    jobs = tmp_path/"jobs"
    jobs.mkdir()
    out = worker.prepare(source, jobs, kind, worker._generation(source),
                         max_bytes=8*1024**2, timeout=30, route=route)
    data = out.read_bytes()
    assert data[4:8] == b"ftyp" and data.index(b"moov") < data.index(b"mdat")
    assert len(probe(out)["streams"]) == len(expected)
    assert abs(float(probe(source)["format"]["duration"]) -
               float(probe(out)["format"]["duration"])) < .15
    for original, selected in expected:
        hashes = packet_hashes(source, original)
        assert hashes and hashes == packet_hashes(out, selected)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
def test_missing_explicit_soundtrack_is_not_published_as_silent_video(tmp_path):
    import portal_media

    source = tmp_path / "one-track.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=10", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000", "-t", "1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-threads", "2", str(source)], check=True, timeout=30)
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    with pytest.raises(portal_media.MediaError) as exc:
        worker.prepare(source, jobs, "video", worker._generation(source),
                       max_bytes=8*1024**2, timeout=30, route=Route("transcode", 0, 2))
    assert exc.value.status == 422
    assert not list(jobs.iterdir()), "failed output must not be retained"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original
