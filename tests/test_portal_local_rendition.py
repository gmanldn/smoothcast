"""Local rendition worker tests: no receiver or network, synthetic media only."""
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal_local_rendition as local
import portal_media


def test_command_profile_and_verified_content_key(tmp_path):
    source, target = tmp_path / "original.avi", tmp_path / "media.mp4"
    for kind in ("video", "audio"):
        args = local.command("ffmpeg", source, target, kind, local.MAX_BYTES)
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        assert "concat" not in args[args.index("-format_whitelist") + 1]
        assert "hls" not in args[args.index("-format_whitelist") + 1]
        assert args[args.index("-i") + 1] == "file:" + str(source)
        assert args[args.index("-movflags") + 1] == "+faststart"
        assert args[args.index("-fs") + 1] == str(local.MAX_BYTES)
        assert "-n" in args and args[-1] == str(target)
    assert local.rendition_key("a"*64, "audio") != local.rendition_key("a"*64, "video")
    assert local.rendition_key("a"*64, "audio") != local.rendition_key("b"*64, "audio")
    with pytest.raises(ValueError):
        local.rendition_key("sampled-hash", "video")


@pytest.mark.parametrize("failure", ["changed", "cancel", "timeout", "encoder", "limit"])
def test_failure_cleans_private_job_directory(tmp_path, monkeypatch, failure):
    source = tmp_path / "source.avi"
    source.write_bytes(b"synthetic")
    generation = local._generation(source)
    root = tmp_path / "jobs"
    root.mkdir()
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "fake-ffmpeg")
    monkeypatch.setattr(local.shutil, "disk_usage", lambda _: SimpleNamespace(free=local.MAX_BYTES*2))
    class Process:
        stdout = None
        returncode = 1 if failure == "encoder" else 0
        killed = False
        def poll(self):
            return None if failure in {"cancel", "timeout"} and not self.killed else self.returncode
        def kill(self):
            self.killed = True
        def wait(self, timeout=None):
            return self.returncode
    process = Process()
    def popen(args, **kwargs):
        target = Path(args[-1])
        target.write_bytes(b"x" * (2*1024**2 if failure == "limit" else 100))
        if failure == "changed":
            source.write_bytes(b"changed source bytes")
        return process
    now = iter((0, 2))
    with pytest.raises(portal_media.MediaError):
        local.prepare(source, root, "video", generation, max_bytes=2*1024**2,
                      timeout=1, popen=popen, cancelled=lambda: failure == "cancel" and bool(list(root.iterdir())),
                      clock=lambda: next(now, 2))
    assert not list(root.iterdir())
    if failure in {"cancel", "timeout"}:
        assert process.killed


def test_stale_source_is_refused_before_spawning(tmp_path):
    source = tmp_path / "source.avi"
    source.write_bytes(b"synthetic")
    with pytest.raises(portal_media.MediaError) as exc:
        local.prepare(source, tmp_path, "video", "0"*64,
                      popen=lambda *a, **kw: pytest.fail("stale source spawned encoder"))
    assert exc.value.status == 409


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg tools")
def test_synthetic_incompatible_video_becomes_seekable_mp4(tmp_path):
    source = tmp_path / "sample.avi"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10",
                    "-t", "2", "-c:v", "mpeg4", str(source)], check=True, timeout=30)
    root = tmp_path / "jobs"
    root.mkdir()
    output = local.prepare(source, root, "video", local._generation(source),
                           max_bytes=8*1024**2, timeout=30)
    data = output.read_bytes()
    assert data[4:8] == b"ftyp" and data.index(b"moov") < data.index(b"mdat")
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
                             "-of", "csv=p=0", str(output)], check=True, capture_output=True, timeout=15)
    assert b"h264" in result.stdout
    assert source.is_file()
