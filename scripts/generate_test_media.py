#!/usr/bin/env python3
"""Generate small, deterministic SmoothCast device-qualification media.

Only local FFmpeg ``lavfi`` sources are used. Missing optional encoders are
reported as skips; this tool never discovers or contacts a receiver.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys


@dataclass(frozen=True)
class Fixture:
    filename: str
    encoder: str
    source: str
    options: tuple[str, ...]
    seconds: float


VIDEO_CASES = (
    ("h264-1080p.mp4", "libx264", "1920x1080", "30", ("-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p")),
    ("h264-4k.mp4", "libx264", "3840x2160", "30", ("-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p")),
    ("hevc-1080p.mkv", "libx265", "1920x1080", "30", ("-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p", "-x265-params", "pools=1:frame-threads=1")),
    ("hevc-10bit.mkv", "libx265", "1280x720", "24", ("-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p10le", "-x265-params", "pools=1:frame-threads=1")),
    ("vp9-720p.webm", "libvpx-vp9", "1280x720", "24", ("-deadline", "realtime", "-cpu-used", "8", "-threads", "1", "-b:v", "500k")),
    ("interlaced-h264.mkv", "libx264", "1280x720", "25", ("-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p", "-flags", "+ilme+ildct", "-top", "1")),
)
AUDIO_CASES = (
    ("audio-aac.m4a", "aac"),
    ("audio-ac3.mka", "ac3"),
    ("audio-eac3.mka", "eac3"),
    ("audio-opus.mka", "libopus"),
    ("audio-flac.mka", "flac"),
)
_ENCODER_ROW = re.compile(r"^\s*[A-Z.]{6}\s+(\S+)")


class MediaGenerationError(RuntimeError):
    pass


def _srt_time(milliseconds: int) -> str:
    seconds, ms = divmod(milliseconds, 1000)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"


def subtitle_fixture(duration: float) -> str:
    end = max(1, int(duration * 1000) - 100)
    return (f"1\n00:00:00,000 --> {_srt_time(end)}\n"
            "SmoothCast subtitle fixture\n")


def available_encoders(ffmpeg: str = "ffmpeg") -> set[str]:
    result = subprocess.run([ffmpeg, "-hide_banner", "-encoders"],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise MediaGenerationError(f"could not list FFmpeg encoders: {result.stderr[-400:]}")
    return {m.group(1) for line in result.stdout.splitlines()
            if (m := _ENCODER_ROW.match(line))}


def _run(command: list[str], output: Path, *, dry_run: bool) -> str:
    if dry_run:
        return "would generate"
    result = subprocess.run(command, capture_output=True, text=True, timeout=300)
    if result.returncode:
        output.unlink(missing_ok=True)
        raise MediaGenerationError(
            f"FFmpeg failed for {output.name}: {result.stderr[-500:]}")
    if not output.is_file() or output.stat().st_size == 0:
        raise MediaGenerationError(f"FFmpeg produced no media for {output.name}")
    return "generated"


def generate(output_dir: Path, *, ffmpeg: str = "ffmpeg", duration: float = 3,
             long_duration: float = 600, dry_run: bool = False) -> tuple[list[str], list[str]]:
    """Write the synthetic corpus and return ``(generated, skipped)`` names."""
    if not 0.5 <= duration <= 30:
        raise ValueError("duration must be between 0.5 and 30 seconds")
    if not duration <= long_duration <= 3600:
        raise ValueError("long duration must be at least duration and at most 3600 seconds")
    encoders = available_encoders(ffmpeg)
    av1 = "libsvtav1" if "libsvtav1" in encoders else "libaom-av1"
    video_cases = list(VIDEO_CASES) + [
        ("av1-720p.mkv", av1, "1280x720", "24",
         (("-preset", "12", "-threads", "1") if av1 == "libsvtav1"
          else ("-cpu-used", "8", "-threads", "1", "-crf", "40", "-b:v", "0")))
    ]
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: list[str] = []
    skipped: list[str] = []

    def emit(name: str, encoder: str, command: list[str]) -> None:
        if encoder not in encoders:
            skipped.append(f"{name} (missing encoder {encoder})")
            return
        result = _run(command, output_dir / name, dry_run=dry_run)
        if result == "generated" or dry_run:
            generated.append(name)

    for filename, encoder, size, fps, options in video_cases:
        seconds = long_duration if filename == "long-pause-h264.mp4" else duration
        emit(filename, encoder, [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-fflags", "+bitexact", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}",
             "-t", str(seconds), "-an", "-map_metadata", "-1", "-threads", "1",
             "-c:v", encoder, "-flags:v", "+bitexact", *options, str(output_dir / filename)])

    # A low-rate, low-resolution long clip is useful for pause/resume without
    # making the fixture pack large. The short clip isolates end-of-media.
    emit("long-pause-h264.mp4", "libx264", [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-fflags", "+bitexact", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=5",
         "-t", str(long_duration), "-an", "-map_metadata", "-1", "-threads", "1",
         "-c:v", "libx264", "-flags:v", "+bitexact", "-preset", "ultrafast", "-crf", "38", "-pix_fmt", "yuv420p",
         str(output_dir / "long-pause-h264.mp4")])
    emit("end-of-media.mp4", "libx264", [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-fflags", "+bitexact", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10",
         "-t", str(duration), "-an", "-map_metadata", "-1", "-threads", "1",
         "-c:v", "libx264", "-flags:v", "+bitexact", "-preset", "ultrafast", "-crf", "35", "-pix_fmt", "yuv420p",
         str(output_dir / "end-of-media.mp4")])

    for filename, encoder in AUDIO_CASES:
        emit(filename, encoder, [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-fflags", "+bitexact", "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}",
             "-map_metadata", "-1", "-threads", "1", "-flags:a", "+bitexact", "-c:a", encoder,
             str(output_dir / filename)])

    multi = output_dir / "multi-audio.mkv"
    if "libx264" not in encoders or "aac" not in encoders:
        skipped.append("multi-audio.mkv (requires libx264 and aac)")
    else:
        emit("multi-audio.mkv", "libx264", [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-fflags", "+bitexact", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=10:duration={duration}",
             "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}",
             "-f", "lavfi", "-i", f"sine=frequency=880:sample_rate=48000:duration={duration}",
             "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-map_metadata", "-1",
             "-threads", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
             "-metadata:s:a:0", "title=440 Hz", "-metadata:s:a:1", "title=880 Hz", str(multi)])

    sidecar = output_dir / "subtitles.srt"
    if not dry_run:
        sidecar.write_text(subtitle_fixture(duration), encoding="utf-8", newline="\n")
    generated.append(sidecar.name)
    if "libx264" in encoders and "srt" in encoders:
        emit("embedded-text-subs.mkv", "libx264", [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-fflags", "+bitexact", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=10:duration={duration}",
             "-i", str(sidecar), "-map", "0:v:0", "-map", "1:0", "-map_metadata", "-1",
             "-threads", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
             "-pix_fmt", "yuv420p", "-c:s", "srt", "-flags:v", "+bitexact", str(output_dir / "embedded-text-subs.mkv")])
    else:
        skipped.append("embedded-text-subs.mkv (requires libx264 and srt)")
    return generated, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="directory for generated synthetic media")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg executable")
    parser.add_argument("--duration", type=float, default=3, help="short fixture length (0.5–30 s)")
    parser.add_argument("--long-duration", type=float, default=600, help="pause fixture length (duration–3600 s)")
    parser.add_argument("--dry-run", action="store_true", help="report encoder availability without writing media")
    args = parser.parse_args(argv)
    try:
        generated, skipped = generate(args.output_dir, ffmpeg=args.ffmpeg,
                                       duration=args.duration,
                                       long_duration=args.long_duration,
                                       dry_run=args.dry_run)
    except (OSError, subprocess.SubprocessError, ValueError, MediaGenerationError) as exc:
        print(f"Could not generate qualification media: {exc}", file=sys.stderr)
        return 2
    for name in generated:
        print(f"{('Would generate' if args.dry_run else 'Generated')} {name}")
    for name in skipped:
        print(f"Skipped {name}")
    if not generated:
        print("No media generated; install FFmpeg with supported encoders.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
