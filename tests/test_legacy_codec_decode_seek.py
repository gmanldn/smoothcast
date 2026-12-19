"""Per-family decode + seek evidence for legacy codecs/containers (Refs #8198).

Tiny lavfi-generated fixtures (no external media). Skips cleanly without ffmpeg
or when this build lacks a given encoder; never counts a skip as a pass.
"""
import shutil
import subprocess

import pytest

FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")

AUDIO = [("mp2", "mp2", ["-c:a", "mp2"]),
         ("wav_adpcm_ima", "wav", ["-c:a", "adpcm_ima_wav"]),
         ("flac", "flac", ["-c:a", "flac"]),
         ("asf_wmav2", "asf", ["-c:a", "wmav2"]),
         ("ac3", "ac3", ["-c:a", "ac3"])]
VIDEO = [("asf_msmpeg4", "asf", ["-c:v", "msmpeg4"]),
         ("mpeg_ps_mpeg2", "mpeg", ["-c:v", "mpeg2video"]),
         ("avi_mjpeg", "avi", ["-c:v", "mjpeg"]),
         ("realmedia_rv20", "rm", ["-c:v", "rv20", "-g", "5"])]


def _run(args):
    return subprocess.run([FFMPEG, "-v", "error", "-nostdin", *args],
                          capture_output=True, timeout=60)


def _encoder_ok(codec):
    out = subprocess.run([FFMPEG, "-hide_banner", "-encoders"],
                         capture_output=True, text=True, timeout=30).stdout
    return any(len(p) > 1 and p[1] == codec for p in map(str.split, out.splitlines()))


def _make(tmp_path, name, ext, codec_args, src):
    codec = codec_args[1]
    if not _encoder_ok(codec):
        pytest.skip(f"encoder {codec} not in this ffmpeg build")
    path = tmp_path / f"{name}.{ext}"
    r = _run(["-f", "lavfi", "-i", src, "-t", "2", *codec_args, str(path)])
    if r.returncode or not path.exists():
        pytest.skip(f"cannot build fixture: {r.stderr.decode()[:120]}")
    return path


def _decoded_bytes(path, stream, seek=None):
    pre = ["-ss", str(seek)] if seek else []
    r = _run([*pre, "-i", str(path), "-map", f"0:{stream}",
              "-f", "rawvideo" if stream == "v" else "s16le", "-"])
    assert r.returncode == 0, r.stderr.decode()
    return len(r.stdout)


@pytest.mark.parametrize("name,ext,codec", AUDIO, ids=[a[0] for a in AUDIO])
def test_audio_family_decodes_samples_and_seeks(tmp_path, name, ext, codec):
    p = _make(tmp_path, name, ext, codec, "sine=frequency=440:sample_rate=44100")
    full = _decoded_bytes(p, "a")
    after_seek = _decoded_bytes(p, "a", seek=1)
    assert full > 100_000
    assert 0 < after_seek < full * 0.75


@pytest.mark.parametrize("name,ext,codec", VIDEO, ids=[v[0] for v in VIDEO])
def test_video_family_decodes_frames_and_seeks(tmp_path, name, ext, codec):
    p = _make(tmp_path, name, ext, codec, "testsrc=size=64x48:rate=10")
    full = _decoded_bytes(p, "v")
    after_seek = _decoded_bytes(p, "v", seek=1)
    assert full >= 64 * 48 * 3 // 2 * 10
    assert 0 < after_seek < full * 0.75


def test_dv_family_decodes_frames_and_seeks(tmp_path):
    p = _make(tmp_path, "dv", "dv", ["-c:v", "dvvideo", "-pix_fmt", "yuv411p", "-s", "720x480"],
              "testsrc=size=720x480:rate=30000/1001")
    full = _decoded_bytes(p, "v")
    after_seek = _decoded_bytes(p, "v", seek=1)
    assert full >= 720 * 480 * 50
    assert 0 < after_seek < full * 0.75


def _gap_report():
    from legacy_codec_gap import report
    out = [subprocess.run([FFMPEG, "-hide_banner", f"-{k}"], capture_output=True,
                          text=True, timeout=30).stdout for k in ("codecs", "demuxers")]
    rep = report(*out)
    if rep is None:
        pytest.skip("ffmpeg listings unreadable")
    return rep


def test_tracker_gap_reported_honestly_when_demuxer_absent():
    # No encoder exists for tracker modules: pin the report to the real build.
    demux = subprocess.run([FFMPEG, "-hide_banner", "-demuxers"], capture_output=True,
                           text=True, timeout=30).stdout
    present = any(n in demux.split() for n in ("libopenmpt", "mod", "xm", "s3m", "it"))
    assert ("container:libopenmpt" not in _gap_report()["missing"]) == present


def test_midi_is_reported_out_of_scope_never_covered():
    rep = _gap_report()
    assert "midi" in rep["out_of_scope"]
    assert not any("midi" in m for m in rep["missing"])
