"""Temporary: the codecs every source really ends up as, read from the stream. Never merged."""
import json, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, "src")
import streamer  # noqa: E402

T = Path(tempfile.mkdtemp())


def sh(*a, **k):
    return subprocess.run([str(x) for x in a], check=True, **k)


def sps(ts):
    raw = sh("ffmpeg", "-v", "error", "-i", ts, "-map", "0:v", "-c", "copy", "-f", "h264", "-", capture_output=True).stdout
    found = set()
    at = raw.find(b"\0\0\1")
    while at >= 0:
        if raw[at + 3] & 31 == 7:
            found.add("avc1." + raw[at + 4:at + 7].hex())
        at = raw.find(b"\0\0\1", at + 3)
    return sorted(found)


VIDEO = {
    "160x90 h264": ("testsrc2=s=160x90:r=24", ["-c:v", "libx264", "-preset", "ultrafast"], (160, 90), 24, ()),
    "1080p50 h264": ("testsrc2=s=1920x1080:r=50", ["-c:v", "libx264", "-preset", "ultrafast"], (1920, 1080), 50, ("-r", "30")),
    "4K30 HEVC 10-bit": ("testsrc2=s=3840x2160:r=30", ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=error"], (3840, 2160), 30, ()),
    "4:4:4 h264": ("testsrc2=s=640x360:r=25", ["-c:v", "libx264", "-pix_fmt", "yuv444p"], (640, 360), 25, ()),
    "interlaced MPEG-2": ("testsrc2=s=720x576:r=25", ["-c:v", "mpeg2video", "-flags", "+ildct+ilme"], (720, 576), 25, ()),
    "odd size VP9": ("testsrc2=s=641x361:r=25", ["-c:v", "libvpx-vp9", "-cpu-used", "8", "-deadline", "realtime"], (641, 361), 25, ()),
}
for label, (src, codec, size, fps, more) in VIDEO.items():
    film = T / "v.mkv"
    sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-t", "3", *codec, film)
    for quality in streamer.QUALITY_QP:
        session = streamer.Session()
        sh("ffmpeg", "-v", "error", "-y", "-i", film, *session._codec_args(quality, True),
           *session._filter_args(False, None, True, 1.0, video_size=size, source_fps=fps, quality=quality), *more,
           "-force_key_frames", "expr:gte(t,n_forced*2)", "-f", "mpegts", T / "o.ts")
        print("ROUTE video", label, quality, sps(T / "o.ts"), flush=True)
for label, args in {"AC-3 5.1": ["-c:a", "ac3", "-ac", "6"], "E-AC-3": ["-c:a", "eac3"], "MP3 mono 22.05 kHz": ["-c:a", "libmp3lame", "-ac", "1", "-ar", "22050"],
                    "FLAC 96 kHz": ["-c:a", "flac", "-ar", "96000"], "FLAC 192 kHz": ["-c:a", "flac", "-ar", "192000"],
                    "PCM 8 kHz mono": ["-c:a", "pcm_s16le", "-ac", "1", "-ar", "8000"], "Opus": ["-c:a", "libopus"], "AAC stereo": ["-c:a", "aac", "-ac", "2"]}.items():
    sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=r=48000", "-t", "3", *args, T / "a.mka")
    sh("ffmpeg", "-v", "error", "-y", "-i", T / "a.mka", "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-f", "mpegts", T / "a.ts")
    got = json.loads(sh("ffprobe", "-v", "error", "-show_entries", "stream=codec_name,profile,sample_rate,channels", "-of", "json", T / "a.ts", capture_output=True, text=True).stdout)
    print("ROUTE sound", label, json.dumps(got["streams"]), flush=True)
