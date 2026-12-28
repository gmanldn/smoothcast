#!/usr/bin/env python3
"""Generate the real-media fixture corpus with FFmpeg, plus its manifest (#9201).

Every input is synthetic (lavfi, or text/bitmap subtitles written here). The
media is never committed. A file whose encoder is missing is listed in the
manifest with ``generated: false`` and the reason.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple

SECONDS = "10"
MAX_SECONDS = 90  # on a two-core runner (#9201)
MIN_GENERATED = 10
_ASS = (
    "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:01.00,0:00:04.00,Default,,0,0,0,,Corpus ASS line\n"
)
_SRT = "1\n00:00:01,000 --> 00:00:04,000\nCorpus SRT line\n"


def _video(size: str, rate: str, filters: str = "") -> list[str]:
    source = f"testsrc2=size={size}:rate={rate}" + (f",{filters}" if filters else "")
    return ["-f", "lavfi", "-i", source]


def _tone(frequency: int = 440) -> list[str]:
    return ["-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000"]


def _x264(*extra: str) -> list[str]:
    return ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-profile:v", "high", "-x264-params", "8x8dct=1", *extra]


def _x265(pixel_format: str, params: str = "") -> list[str]:
    return ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", pixel_format,
            "-x265-params", "log-level=error:qp=42:bframes=0:scenecut=0:rc-lookahead=0"
            + (f":{params}" if params else "")]


def _audio(codec: str, channels: str = "stereo", *extra: str) -> list[str]:
    return ["-c:a", codec, "-af", f"aformat=channel_layouts={channels}", *extra]


def _pgs() -> bytes:
    """One 64x32 white box shown from 1 s to 4 s, as a PGS (.sup) stream.

    FFmpeg cannot turn text into bitmap subtitles, but it re-encodes this
    bitmap as a DVD subtitle.
    """
    def segment(seconds: int, kind: int, body: bytes) -> bytes:
        return b"PG" + struct.pack(">IIBH", seconds * 90000, 0, kind, len(body)) + body

    def composition(number: int, objects: int, state: int) -> bytes:
        return struct.pack(">HHBHBBBB", 720, 576, 0x10, number, state, 0, 0, objects)

    window = struct.pack(">BBHHHH", 1, 0, 100, 400, 64, 32)
    row = bytes((0, 0xC0, 64, 1, 0, 0))  # 64 pixels of colour 1, then end of line
    image = struct.pack(">HH", 64, 32) + row * 32
    bitmap = struct.pack(">HBB", 0, 0, 0xC0) + len(image).to_bytes(3, "big") + image
    palette = bytes((0, 0, 1, 235, 128, 128, 255))
    placed = struct.pack(">HBBHH", 0, 0, 0, 100, 400)
    return b"".join((
        segment(1, 0x16, composition(0, 1, 0x80) + placed), segment(1, 0x17, window),
        segment(1, 0x14, palette), segment(1, 0x15, bitmap), segment(1, 0x80, b""),
        segment(4, 0x16, composition(1, 0, 0)), segment(4, 0x17, window), segment(4, 0x80, b""),
    ))


class _Fixture(NamedTuple):
    name: str
    encoders: tuple[str, ...]
    arguments: list[str]
    video_loop: list[str] | None = None


def _specs(work: Path, encoders: set[str]) -> list[_Fixture]:
    srt, ass, sup = work / "text.srt", work / "styled.ass", work / "bitmap.sup"
    srt.write_text(_SRT, encoding="utf-8")
    ass.write_text(_ASS, encoding="utf-8")
    sup.write_bytes(_pgs())
    av1 = "libaom-av1" if "libsvtav1" not in encoders and "libaom-av1" in encoders else "libsvtav1"
    av1_speed = ["-preset", "12"] if av1 == "libsvtav1" else ["-cpu-used", "8", "-row-mt", "1"]
    small = _video("1280x720", "30") + _tone()
    hdr = ("hdr10=1:repeat-headers=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
           "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):"
           "max-cll=1000,400")
    return [
        _Fixture(
            "h264_high40_1080p30_aac.mp4", ("libx264", "aac"),
            _tone() + _audio("aac"),
            _video("1920x1080", "30") + _x264("-level", "4.0")),
        _Fixture(
            "h264_high42_1080p60_aac.mkv", ("libx264", "aac"),
            _tone() + _audio("aac"),
            _video("1920x1080", "60") + _x264("-level", "4.2")),
        _Fixture(
            "hevc_main10_2160p24_hdr10_eac3.mkv", ("libx265", "eac3"),
            _tone() + _audio("eac3", "5.1"),
            _video("3840x2160", "24", "format=yuv420p10le,setparams=color_primaries=bt2020:"
                   "color_trc=smpte2084:colorspace=bt2020nc") + _x265("yuv420p10le", hdr)),
        _Fixture(
            "hevc_main_1080p30_ac3.mp4", ("libx265", "ac3"),
            _tone() + _audio("ac3", "5.1") + ["-tag:v", "hvc1"],
            _video("1920x1080", "30") + _x265("yuv420p")),
        _Fixture(
            "vp9_1080p30_opus.webm", ("libvpx-vp9", "libopus"),
            _tone() + _audio("libopus"),
            _video("1920x1080", "30") + ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1",
               "-pix_fmt", "yuv420p"]),
        _Fixture(
            "av1_1080p30_opus.mkv", (av1, "libopus"),
            _tone() + _audio("libopus"),
            _video("1920x1080", "30") + ["-c:v", av1, *av1_speed, "-pix_fmt", "yuv420p"]),
        _Fixture(
            "mpeg2_576i25_mp2.ts", ("mpeg2video", "mp2"),
            _video("720x576", "50", "tinterlace=interleave_top,fieldorder=tff") + _tone()
            + ["-c:v", "mpeg2video", "-flags", "+ildct+ilme", "-b:v", "5M", "-pix_fmt", "yuv420p"]
            + _audio("mp2")),
        _Fixture(
            "h264_vfr.mkv", ("libx264", "aac"),
            _video("1280x720", "30", r"select=lt(t\,5)+not(mod(n\,3))") + _tone() + _x264()
            + ["-fps_mode", "vfr"] + _audio("aac")),
        # Rotation is a container tag, so it is added by a second, copying pass.
        _Fixture(
            "h264_rotated_720x405.mov", ("libx264", "aac"),
            _video("720x406", "30", "crop=720:405:0:0:exact=1") + _tone()
            + ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv444p"] + _audio("aac")),
        _Fixture(
            "h264_multitrack_text_subs.mkv", ("libx264", "aac", "srt", "ass"),
            small + _tone(880) + ["-i", str(srt), "-i", str(ass),
                                  "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3", "-map", "4"]
            + _x264() + _audio("aac") + ["-c:s:0", "srt", "-c:s:1", "ass"]),
        _Fixture(
            "h264_dvd_bitmap_subs.mkv", ("libx264", "aac", "dvdsub"),
            # FFmpeg zeroes the first PGS timestamp. Restore the start and
            # use the clear event for duration instead of UINT32_MAX.
            small + ["-itsoffset", "1", "-fix_sub_duration", "-i", str(sup),
                     "-map", "0:v", "-map", "1:a", "-map", "2:s"]
            + _x264() + _audio("aac") + ["-c:s", "dvdsub"]),
        _Fixture("flac_stereo.flac", ("flac",), _tone() + _audio("flac")),
        _Fixture("mp3_stereo.mp3", ("libmp3lame",), _tone() + _audio("libmp3lame")),
    ]


def _run(command: list[str]) -> str:
    done = subprocess.run(command, capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)
    if done.returncode:
        raise RuntimeError(f"{command[0]} exited {done.returncode}: {done.stderr[-2000:]}")
    return done.stdout


def probe(path: Path) -> dict:
    """The manifest facts of one media file, as ``ffprobe`` reports them."""
    data = json.loads(_run(["ffprobe", "-v", "error", "-of", "json",
                            "-show_format", "-show_streams", str(path)]))
    streams = data["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = [s for s in streams if s["codec_type"] == "audio"]
    return {
        "container": data["format"]["format_name"],
        "video_codec": video.get("codec_name"),
        "profile": video.get("profile"),
        "level": video.get("level"),
        "pixel_format": video.get("pix_fmt"),
        "width": video.get("width"),
        "height": video.get("height"),
        "frame_rate": video.get("avg_frame_rate"),
        "audio_codec": audio[0]["codec_name"] if audio else None,
        "channels": audio[0]["channels"] if audio else None,
        "audio_tracks": len(audio),
        "subtitle_codecs": [s["codec_name"] for s in streams if s["codec_type"] == "subtitle"],
    }


def generate(out: Path, only: set[str] | None = None) -> dict:
    """Build the corpus in *out*, write ``manifest.json`` there and return it.

    *only* limits the build to the named files.
    """
    out.mkdir(parents=True, exist_ok=True)
    listing = _run(["ffmpeg", "-hide_banner", "-encoders"])
    encoders = {line.split()[1] for line in listing.splitlines() if len(line.split()) > 1}
    ffmpeg = ["ffmpeg", "-hide_banner", "-v", "error", "-y"]
    files = []
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        for name, needed, arguments, video_loop in _specs(work, encoders):
            if only is not None and name not in only:
                continue
            missing = sorted(set(needed) - encoders)
            if missing:
                files.append({"name": name, "generated": False,
                              "reason": f"missing FFmpeg encoder: {', '.join(missing)}"})
                continue
            target = out / name
            if video_loop:
                # One second is an integral number of frames at each HD/UHD
                # rate. Copy whole GOPs while encoding audio continuously.
                clip = work / "loop.mp4"
                _run([*ffmpeg, *video_loop, "-t", "1", str(clip)])
                arguments = ["-stream_loop", "-1", "-i", str(clip), *arguments, "-c:v", "copy"]
            rotate = name.endswith(".mov")
            first = work / name if rotate else target
            _run([*ffmpeg, *arguments, "-t", SECONDS, str(first)])
            if rotate:
                _run([*ffmpeg, "-display_rotation", "90", "-i", str(first), "-c", "copy",
                      str(target)])
            files.append({"name": name, "generated": True, **probe(target)})
    manifest = {"files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def system() -> str:
    """The system a result was measured on, e.g. ``Ubuntu 24.04.1 LTS x86_64``."""
    try:
        name = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:  # not Linux, or no os-release file
        name = f"{platform.system()} {platform.release()}"
    return f"{name} {platform.machine()}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path, help="directory for the media")
    parser.add_argument("--limit", type=float, metavar="SECONDS",
                        help=f"fail if building takes longer; the target is {MAX_SECONDS} on two cores")
    args = parser.parse_args(argv)
    began = time.monotonic()
    manifest = generate(args.out)
    took = time.monotonic() - began
    for entry in manifest["files"]:
        print(entry["name"], "ok" if entry["generated"] else entry["reason"])
    made = sum(entry["generated"] for entry in manifest["files"])
    print(f"{made} of {len(manifest['files'])} files in {took:.1f} s on {system()}")
    if made < MIN_GENERATED:
        print(f"fewer than {MIN_GENERATED} files were generated", file=sys.stderr)
        return 1
    if args.limit is not None and took > args.limit:
        print(f"took longer than {args.limit:g} s", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
