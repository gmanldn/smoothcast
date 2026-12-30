"""Prove that this copy of SmoothCast can check and convert a film (#530). No GTK.

``SmoothCastCLI --_smoothcast-media-selftest`` makes a few seconds of test
picture and sound in a private temporary folder, reads it with the app's own
check, then converts it to HLS with the exact command a cast uses. Everything a
cast would write goes to that folder, so a running SmoothCast is not disturbed.
It opens no window, starts no stream server and contacts no receiver or network.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import demo_session
import media_tools

# What the cast, browser and DLNA conversions ask FFmpeg for.
NEEDED: dict[str, tuple[str, ...]] = {
    "encoders": ("libx264", "aac"),
    "muxers": ("hls", "mpegts", "mp4"),
    "filters": ("subtitles", "overlay", "scale", "fps", "format", "setpts", "transpose", "yadif", "eq", "hue",
                "unsharp", "tonemap", "zscale", "aresample", "atempo", "volume", "loudnorm", "alimiter",
                "acompressor", "mcompand", "equalizer", "bass", "treble", "pan", "adelay", "speechnorm", "afftdn"),
}
CAPTION = "1\n00:00:00,000 --> 00:00:05,000\nSmoothCast caption check\n"
SECONDS = 5


class _Converted(Exception):
    """The first segments exist; stops the cast before a stream server or receiver."""


def _output(args: list[str], timeout: float = 60) -> str:
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(f"FFmpeg exit {result.returncode}: {result.stderr.strip()[-600:]}")
    return result.stdout


def missing_features(ffmpeg: str) -> list[str]:
    """The exact encoders, muxers and filters this FFmpeg lacks."""
    missing: list[str] = []
    for kind, names in NEEDED.items():
        listed = set(re.findall(r"^\s*[A-Z.|]+\s+([\w,]+)", _output([ffmpeg, "-hide_banner", f"-{kind}"]), re.M))
        missing += [f"{kind[:-1]}: {name}" for name in names if name not in listed]
    return missing


def _make_sample(ffmpeg: str, target: Path) -> None:
    _output([ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
             "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={SECONDS}",
             "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={SECONDS}",
             "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(target)])


def _convert(streamer, media, *, audio_profile: str, captions: Path | None) -> dict:
    """Run the real cast conversion until its first segments are ready, then read one back."""
    found: dict = {}

    class Conversion(streamer.Session):
        def _start_server(self, *_args, **_kwargs) -> None:
            if not self._wait_for_segments(90):
                raise RuntimeError(f"no HLS segments: {self.log_tail()}")
            segments = sorted(streamer.ROOT.glob(self._segment_pattern))
            first = streamer.ffprobe(segments[0])
            found.update(segments=len(segments), video=first.vcodec, audio=first.acodec,
                         width=first.width, height=first.height)
            raise _Converted

    session = Conversion()
    session.used_software_fallback = True  # the encoder every PC has
    try:
        session.start_transcode(media, 0.0, device="self-test", device_ip="127.0.0.1", quality="balanced",
                                audio_profile=audio_profile, subs_file=captions, burn_subs=captions is not None,
                                title="Self-test")
    except _Converted:
        return found
    raise RuntimeError("the conversion ended without a result")


def run() -> dict:
    """The whole check as a report without paths. ``ok`` is true only if every part worked."""
    result: dict = {"ok": False, "media": media_tools.report(), "missing_features": []}
    if not result["media"]["ok"]:
        result["problem"] = "FFmpeg tools are missing or do not run"
        return result
    ffmpeg = media_tools.resolve_media_tool("ffmpeg")
    result["missing_features"] = missing_features(ffmpeg)
    if result["missing_features"]:
        result["problem"] = "FFmpeg lacks a feature SmoothCast needs"
        return result
    if "streamer" in sys.modules:  # its folders are fixed at import
        raise RuntimeError("the self-test needs its own process")
    with demo_session.isolated_demo_profile() as profile:
        os.environ.update(profile.environment(), APPDATA=str(profile.config_home),
                          LOCALAPPDATA=str(profile.cache_home))
        import streamer
        if profile.root not in Path(streamer.ROOT).resolve().parents:
            raise RuntimeError("the self-test could not use a private folder")
        sample = profile.media_dir / "Self-test film é.mkv"
        _make_sample(ffmpeg, sample)
        media = streamer.ffprobe(sample)
        result["sample"] = {"video": media.vcodec, "audio": media.acodec, "width": media.width,
                            "height": media.height, "seconds": round(media.duration, 1)}
        captions = profile.media_dir / "captions.srt"
        captions.write_text(CAPTION, encoding="utf-8")
        result["hls"] = [_convert(streamer, media, audio_profile="original", captions=None),
                         _convert(streamer, media, audio_profile="night", captions=captions)]
    good = [(item["video"], item["audio"]) for item in (result["sample"], *result["hls"])]
    result["ok"] = good == [("h264", "aac")] * 3
    return result


def main() -> int:
    try:
        result = run()
    except Exception as exc:  # noqa: BLE001 - a support check reports every failure and exits non-zero
        print(f"Media self-test failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        result = {"ok": False, "problem": type(exc).__name__}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1
