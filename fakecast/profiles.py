"""Sanitized Google Cast media capabilities for deterministic fake receivers.

The entries summarize the per-device codec limits in Google's Supported Media
documentation. They guide fake rejection tests; the Cast SDK notes that actual
support varies with receiver hardware and display, so these are not qualification
results.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class CodecLimit:
    codec: str
    profile: str | None
    max_level: tuple[int, int] | None
    max_width: int
    max_height: int
    max_fps: int


@dataclass(frozen=True)
class ReceiverProfile:
    name: str
    codecs: tuple[CodecLimit, ...]


def _limit(
    codec: str,
    profile: str | None,
    level: tuple[int, int] | None,
    width: int,
    height: int,
    fps: int,
) -> CodecLimit:
    return CodecLimit(codec, profile, level, width, height, fps)


PROFILES: dict[str, ReceiverProfile] = {
    "generic": ReceiverProfile("generic", ()),
    # Google's table lists 1st and 2nd generation with identical video limits.
    "chromecast-gen1": ReceiverProfile("chromecast-gen1", (
        _limit("h264", "high", (4, 1), 1280, 720, 60),
        _limit("h264", "high", (4, 1), 1920, 1080, 30),
        _limit("vp8", None, None, 1280, 720, 60),
        _limit("vp8", None, None, 1920, 1080, 30),
    )),
    "chromecast-gen2": ReceiverProfile("chromecast-gen2", (
        _limit("h264", "high", (4, 1), 1280, 720, 60),
        _limit("h264", "high", (4, 1), 1920, 1080, 30),
        _limit("vp8", None, None, 1280, 720, 60),
        _limit("vp8", None, None, 1920, 1080, 30),
    )),
    "chromecast-gen3": ReceiverProfile("chromecast-gen3", (
        _limit("h264", "high", (4, 2), 1920, 1080, 60),
        _limit("vp8", None, None, 1280, 720, 60),
        _limit("vp8", None, None, 1920, 1080, 30),
    )),
    "chromecast-ultra": ReceiverProfile("chromecast-ultra", (
        _limit("h264", "high", (4, 2), 1920, 1080, 60),
        _limit("vp8", None, None, 3840, 2160, 30),
        _limit("h265", "main", (5, 1), 3840, 2160, 60),
        _limit("h265", "main10", (5, 1), 3840, 2160, 60),
        _limit("vp9", "0", (5, 1), 3840, 2160, 60),
        _limit("vp9", "2", (5, 1), 3840, 2160, 60),
    )),
    "chromecast-with-google-tv": ReceiverProfile("chromecast-with-google-tv", (
        _limit("h264", "high", (5, 1), 3840, 2160, 30),
        _limit("h265", "main", (5, 1), 3840, 2160, 60),
        _limit("h265", "main10", (5, 1), 3840, 2160, 60),
        _limit("vp9", "2", None, 3840, 2160, 60),
    )),
    # Google's documented smart-display limits differ even within the Hub family.
    "nest-hub": ReceiverProfile("nest-hub", (
        _limit("h264", "high", (4, 1), 1280, 720, 60),
        _limit("vp9", "0", (4, 0), 1280, 720, 60),
    )),
    "nest-hub-max": ReceiverProfile("nest-hub-max", (
        _limit("h264", "high", (4, 1), 1280, 720, 30),
        _limit("vp9", "0", (4, 0), 1280, 720, 30),
    )),
    "google-tv-streamer": ReceiverProfile("google-tv-streamer", (
        _limit("h264", "high", (5, 2), 3840, 2160, 60),
        _limit("h265", "main", (5, 1), 3840, 2160, 60),
        _limit("h265", "main10", (5, 1), 3840, 2160, 60),
        _limit("vp9", "2", None, 3840, 2160, 60),
        _limit("av1", "main", (5, 1), 3840, 2160, 60),
    )),
}


_LEVEL = re.compile(r"(?:[1-9]|[1-9][0-9])\.[0-9]\Z")


def level_tuple(value: object) -> tuple[int, int] | None:
    """Parse a canonical codec level; reject malformed values without guessing."""
    if value is None:
        return None
    text = str(value)
    if not _LEVEL.fullmatch(text):
        return None
    major, minor = text.split(".")
    return int(major), int(minor)


# H.264 decoders accept every lower profile; other codecs' profiles are not a ladder.
_H264_LADDER = ("constrained baseline", "baseline", "main", "high")


def _profile_fits(codec: str, limit_profile: str, stream_profile: str) -> bool:
    if stream_profile == limit_profile:
        return True
    ladder = _H264_LADDER if codec == "h264" else ()
    return (stream_profile in ladder and limit_profile in ladder
            and ladder.index(stream_profile) < ladder.index(limit_profile))


def supports(profile: str, stream: object) -> bool:
    """Return whether an explicit test stream fits a documented profile."""
    capabilities = PROFILES.get(profile)
    if capabilities is None:
        return False
    if profile == "generic":
        return True
    if not isinstance(stream, dict):
        return False
    codec = str(stream.get("codec", "")).lower()
    video_profile = str(stream.get("profile", "")).lower()
    level = level_tuple(stream.get("level"))
    width = stream.get("width")
    height = stream.get("height")
    fps = stream.get("fps")
    # bool is an int subclass in Python, but not valid probed media geometry.
    if not all(type(value) is int and value > 0 for value in (width, height, fps)):
        return False
    for limit in capabilities.codecs:
        if codec != limit.codec:
            continue
        if limit.profile is not None and not _profile_fits(codec, limit.profile, video_profile):
            continue
        if limit.max_level is not None and (level is None or level > limit.max_level):
            continue
        if width <= limit.max_width and height <= limit.max_height and fps <= limit.max_fps:
            return True
    return False
