"""Local rendition worker tests: no receiver or network, synthetic media only."""
# pytest-lane: heavy
import hashlib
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


@pytest.mark.parametrize("size", [1, 1024, 1024**2, 1024**2 + 1, 3 * 1024**2 + 13])
def test_full_digest_matches_sha256_across_chunk_boundaries(tmp_path, size):
    source = tmp_path / "movie.avi"
    data = (bytes(range(256)) * (size // 256 + 1))[:size]
    source.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()
    assert local.verified_digest(source, local._generation(source)) == expected
    renamed = source.rename(tmp_path / "renamed.avi")
    assert local.verified_digest(renamed, local._generation(renamed)) == expected


def test_middle_byte_change_cannot_reuse_rendition_key(tmp_path):
    source = tmp_path / "movie.avi"
    data = bytearray(b"a" * (4 * 1024**2))
    source.write_bytes(data)
    before = local.verified_digest(source, local._generation(source))
    data[len(data)//2] = ord("b")
    source.write_bytes(data)
    after = local.verified_digest(source, local._generation(source))
    assert before != after
    assert local.rendition_key(before, "video") != local.rendition_key(after, "video")


@pytest.mark.parametrize("failure", ["empty", "oversize", "stale", "cancel", "timeout"])
def test_digest_verification_rejects_unqualified_source(tmp_path, failure):
    source = tmp_path / "movie.avi"
    source.write_bytes(b"x" if failure == "empty" else b"x" * 4096)
    generation = local._generation(source)
    if failure == "empty":
        source.write_bytes(b"")
    if failure == "stale":
        source.write_bytes(b"changed")
    with pytest.raises(portal_media.MediaError):
        local.verified_digest(source, generation,
                              max_bytes=1 if failure == "oversize" else 8192,
                              cancelled=lambda: failure == "cancel",
                              timeout=1,
                              clock=iter((0, 2, 2, 2)).__next__ if failure == "timeout" else lambda: 0)


@pytest.mark.parametrize("mutation", ["replace", "truncate", "append"])
def test_digest_refuses_source_changed_during_hashing(tmp_path, mutation):
    source = tmp_path / "movie.avi"
    source.write_bytes(b"a" * (3 * 1024**2))
    generation = local._generation(source)
    calls = 0

    def clock():
        nonlocal calls
        calls += 1
        if calls == 3:
            if mutation == "replace":
                replacement = tmp_path / "replacement"
                replacement.write_bytes(b"b" * (3 * 1024**2))
                try:
                    replacement.replace(source)
                except PermissionError:
                    pytest.skip("platform refuses replacement of open descriptor")
            elif mutation == "truncate":
                source.write_bytes(b"x")
            else:
                with source.open("ab") as handle:
                    handle.write(b"x")
        return 0

    with pytest.raises(portal_media.MediaError):
        local.verified_digest(source, generation, clock=clock)


def test_digest_does_not_follow_symlink(tmp_path):
    source = tmp_path / "movie.avi"
    source.write_bytes(b"private")
    alias = tmp_path / "alias.avi"
    try:
        alias.symlink_to(source)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(portal_media.MediaError):
        local.verified_digest(alias, local._generation(source))


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="requires FFmpeg tools")
@pytest.mark.parametrize("width,height", [
    (161, 91), (91, 161), (160, 91), (160, 90),
    (1281, 721), (1279, 719), (1280, 2),
])
def test_local_rendition_accepts_odd_video_dimensions(tmp_path, width, height):
    """Real 4:4:4 source, browser-compatible 4:2:0 output, preserved display ratio."""
    import json

    source, output = tmp_path / "sample.mkv", tmp_path / "media.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        f"testsrc=size={width}x{height}:rate=5", "-t", "0.4",
        "-c:v", "ffv1", "-pix_fmt", "yuv444p", "-threads", "1", str(source),
    ], check=True, timeout=15, capture_output=True)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    subprocess.run(local.command("ffmpeg", source, output, "video", 8 * 1024**2),
                   check=True, timeout=20, capture_output=True)
    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,pix_fmt,codec_name,sample_aspect_ratio",
        "-of", "json", str(output),
    ], timeout=15))["streams"][0]
    w, h = info["width"], info["height"]
    numerator, denominator = map(int, info["sample_aspect_ratio"].split(":"))
    assert info["pix_fmt"] == "yuv420p" and info["codec_name"] == "h264"
    assert 2 <= w <= min(1280, width) and h >= 2 and w % 2 == h % 2 == 0
    assert abs((w * numerator) / (h * denominator) / (width / height) - 1) < 0.005
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-f", "null", "-"],
                   check=True, timeout=15, capture_output=True)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
