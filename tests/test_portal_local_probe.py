"""Fresh local codec evidence, no receiver or network."""
from copy import deepcopy
import json
import shutil
import subprocess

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
