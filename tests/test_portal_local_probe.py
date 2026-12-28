"""Fresh local codec evidence, no receiver or network."""
from copy import deepcopy
import json
import shutil
import subprocess
import sys

import pytest

import portal_local_probe as probe
import portal_local_rendition as worker
import portal_local_route as route


RAW = {"format": {"format_name": "matroska,webm", "filename": "/private/movie.mkv"},
       "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                    "profile": "High", "level": 41, "pix_fmt": "yuv420p",
                    "width": 1920, "height": 1080, "disposition": {"default": 1}},
                   {"index": 1, "codec_type": "audio", "codec_name": "aac",
                    "profile": "LC", "channels": 2}]}


def test_sanitized_evidence_feeds_route_policy():
    result = probe.facts(RAW)
    mime = 'video/mp4; codecs="avc1.640029, mp4a.40.2"'
    assert route.choose(result, "video", supported={mime}) == route.Route("remux", 0, 1, mime)
    assert "/private/" not in json.dumps(result)


@pytest.mark.parametrize("mode", ["duplicate", "missing", "bool", "too_many", "unknown_type", "malformed"])
def test_ambiguous_inventory_fails_closed(mode):
    raw = deepcopy(RAW)
    if mode == "duplicate":
        raw["streams"][1]["index"] = 0
    elif mode == "missing":
        del raw["streams"][1]["index"]
    elif mode == "bool":
        raw["streams"][1]["index"] = True
    elif mode == "too_many":
        raw["streams"] = [{"index": i, "codec_type": "audio"} for i in range(129)]
    elif mode == "unknown_type":
        raw["streams"][1]["codec_type"] = "unknown"
    else:
        raw["streams"].append(None)
    assert probe.facts(raw) == {}


def test_command_restricts_local_demuxers(tmp_path):
    path = tmp_path / "source.mkv"
    args = probe.command("ffprobe", path)
    assert args[args.index("-protocol_whitelist")+1] == "file"
    formats = args[args.index("-format_whitelist")+1].split(",")
    assert "matroska" in formats and "concat" not in formats and "hls" not in formats
    assert args[-1] == "file:" + str(path)


@pytest.mark.parametrize("mode", ["success", "stale", "changed", "cancel", "invalid", "oversize", "exit", "timeout"])
def test_worker_bounds_and_generation(tmp_path, monkeypatch, mode):
    source = tmp_path / "source.mkv"
    source.write_bytes(b"source")
    generation = worker._generation(source)
    monkeypatch.setattr(probe.media_tools, "find_media_tool", lambda _: "fake")
    launched = []
    class Proc:
        stdout = None
        returncode = 1 if mode == "exit" else 0
        killed = False
        def poll(self):
            return None if mode in {"cancel", "timeout"} and not self.killed else self.returncode
        def kill(self):
            self.killed = True
        def wait(self, timeout=None):
            return self.returncode
    proc = Proc()
    def popen(args, **kwargs):
        launched.append(args)
        out = kwargs["stdout"]
        out.write(b"{" if mode == "invalid" else b"x"*(probe.MAX_OUTPUT+1)
                  if mode == "oversize" else json.dumps(RAW).encode())
        out.flush()
        if mode == "changed":
            source.write_bytes(b"changed")
        return proc
    if mode == "stale":
        source.write_bytes(b"changed")
    clock = iter((0, 20, 20)).__next__ if mode == "timeout" else lambda: 0
    result = probe.probe(source, generation, popen=popen, clock=clock,
                         cancelled=lambda: mode == "cancel" and bool(launched))
    assert result == (probe.facts(RAW) if mode == "success" else {})
    assert bool(launched) == (mode != "stale")
    if mode in {"cancel", "timeout"}:
        assert proc.killed


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
def test_real_h264_aac_probe_supports_lossless_route(tmp_path):
    source = tmp_path / "source.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=10", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000", "-t", "1",
                    "-c:v", "libx264", "-profile:v", "high", "-level:v", "3.0",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, timeout=30)
    generation = worker._generation(source)
    result = probe.probe(source, generation)
    mime = 'video/mp4; codecs="avc1.64001e, mp4a.40.2"'
    assert route.choose(result, "video", supported={mime}).mode == "remux"
    source.write_bytes(b"replaced")
    assert probe.probe(source, generation) == {}


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
@pytest.mark.parametrize("name,kind,demux,codec,encoder,muxer", [
    ("video.mpg", "video", "mpegvideo", "mpeg2video", "mpeg2video", "mpeg2video"),
    ("video.m4v", "video", "m4v", "mpeg4", "mpeg4", "m4v"),
    ("audio.aac", "audio", "loas", "aac_latm", "aac", "latm"),
])
def test_admitted_elementary_streams_probe_and_prepare(
        tmp_path, name, kind, demux, codec, encoder, muxer):
    import hashlib

    source, output = tmp_path / name, tmp_path / "output.mp4"
    signal = ("testsrc2=size=160x90:rate=25" if kind == "video"
              else "sine=frequency=440:sample_rate=48000")
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", signal, "-t", "0.8",
        "-c:v" if kind == "video" else "-c:a", encoder, "-f", muxer, str(source),
    ], check=True, capture_output=True, timeout=20)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    facts = json.loads(subprocess.check_output(probe.command("ffprobe", source), timeout=15))
    assert facts["format"]["format_name"] == demux
    assert facts["streams"][0]["codec_name"] == codec
    subprocess.run(worker.command("ffmpeg", source, output, kind, 8 * 1024**2),
                   check=True, capture_output=True, timeout=20)
    result = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output),
    ], timeout=15))
    assert result["streams"][0]["codec_name"] == ("h264" if kind == "video" else "aac")
    assert .65 <= float(result["format"]["duration"]) <= 1.05
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(output), "-f", "null", "-"],
                   check=True, capture_output=True, timeout=15)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
@pytest.mark.parametrize("manifest", [
    "ffconcat version 1.0\nfile video.mpg\n",
    "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n"
    "#EXTINF:0.8,\nvideo.mpg\n#EXT-X-ENDLIST\n",
])
def test_elementary_stream_support_does_not_admit_manifests(tmp_path, manifest):
    source, output = tmp_path / "disguised.mpg", tmp_path / "output.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25",
        "-t", "0.8", "-c:v", "mpeg2video", "-f", "mpeg2video", str(tmp_path / "video.mpg"),
    ], check=True, capture_output=True, timeout=20)
    source.write_text(manifest, encoding="utf-8")
    assert subprocess.run(probe.command("ffprobe", source),
                          capture_output=True, timeout=15).returncode != 0
    assert subprocess.run(worker.command("ffmpeg", source, output, "video", 8 * 1024**2),
                          capture_output=True, timeout=15).returncode != 0
    assert not output.exists()


@pytest.mark.parametrize("suffix,kind", [
    (".m2ts", "video"), (".mts", "video"), (".vob", "video"),
    (".flv", "video"), (".ogv", "video"), (".3gp", "video"),
    (".3g2", "video"), (".wma", "audio"), (".oga", "audio"),
    (".mka", "audio"),
])
def test_legacy_media_admission_agrees_across_local_surfaces(tmp_path, suffix, kind):
    import library_index_v2
    import portal_screens
    import portal_upload_names
    import portal_uploads
    import streamer

    name = "sample" + suffix.upper()
    assert portal_upload_names._safe_name(name) == (name, suffix, kind == "audio")
    assert portal_screens.media_kind(suffix.upper()) == kind
    cast_suffixes = streamer.AUDIO_EXTS if kind == "audio" else streamer.VIDEO_EXTS
    index_suffixes = library_index_v2.AUDIO_EXT if kind == "audio" else library_index_v2.VIDEO_EXT
    assert suffix in cast_suffixes and suffix in index_suffixes
    assert not portal_uploads.is_progressively_castable(name, tmp_path / name)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
@pytest.mark.parametrize("suffix,kind,demux,codec,encoder,muxer", [
    ("m2ts", "video", "mpegts", "mpeg2video", "mpeg2video", "mpegts"),
    ("mts", "video", "mpegts", "mpeg2video", "mpeg2video", "mpegts"),
    ("vob", "video", "mpeg", "mpeg2video", "mpeg2video", "vob"),
    ("flv", "video", "flv", "flv1", "flv", "flv"),
    ("ogv", "video", "ogg", "theora", "libtheora", "ogg"),
    ("3gp", "video", "mov", "mpeg4", "mpeg4", "3gp"),
    ("3g2", "video", "mov", "mpeg4", "mpeg4", "3g2"),
    ("wma", "audio", "asf", "wmav2", "wmav2", "asf"),
    ("oga", "audio", "ogg", "vorbis", "libvorbis", "ogg"),
    ("mka", "audio", "matroska", "flac", "flac", "matroska"),
])
def test_legacy_media_decodes_through_bounded_preparation(
        tmp_path, suffix, kind, demux, codec, encoder, muxer):
    import hashlib

    encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                              text=True, timeout=20, check=False).stdout.split()
    if encoder not in encoders and sys.platform != "linux":
        pytest.skip(f"this FFmpeg build has no {encoder} encoder to make the fixture")
    source, output = tmp_path / ("source." + suffix), tmp_path / "prepared.mp4"
    signal = ("testsrc2=size=160x90:rate=25" if kind == "video"
              else "sine=frequency=440:sample_rate=48000")
    extra = ["-mpegts_m2ts_mode", "1"] if suffix in {"m2ts", "mts"} else []
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", signal, "-t", "1.2",
        "-c:v" if kind == "video" else "-c:a", encoder, *extra,
        "-f", muxer, str(source),
    ], check=True, capture_output=True, timeout=20)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    facts = json.loads(subprocess.check_output(probe.command("ffprobe", source), timeout=15))
    assert demux in facts["format"]["format_name"].split(",")
    assert facts["streams"][0]["codec_name"] == codec
    subprocess.run(worker.command("ffmpeg", source, output, kind, 8 * 1024**2),
                   check=True, capture_output=True, timeout=20)
    result = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output),
    ], timeout=15))
    assert result["streams"][0]["codec_name"] == ("h264" if kind == "video" else "aac")
    assert 1.0 <= float(result["format"]["duration"]) <= 1.4
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(output), "-f", "null", "-"],
                   check=True, capture_output=True, timeout=15)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
