"""Conservative local playback route policy (#5062), pure and I/O-free.

A browser's positive codec-specific capability is a hint, not proof of
decoding. Remux only selected compatible streams; uncertain facts go to the
existing bounded transcode fallback. Caller must bind facts to the verified
source generation and keep runtime decoder failure recovery.
"""
from __future__ import annotations

from dataclasses import dataclass

_PROFILE = {"Constrained Baseline": "42e0", "Baseline": "4200",
            "Main": "4d00", "High": "6400"}
_LEVELS = frozenset({10, 11, 12, 13, 20, 21, 22, 30, 31, 32, 40, 41})


@dataclass(frozen=True)
class Route:
    mode: str
    video_index: int | None = None
    audio_index: int | None = None
    mime: str = ""


def _index(row):
    value = row.get("index")
    return value if type(value) is int and 0 <= value <= 65535 else None


def _selected(rows, kind, index):
    candidates = [row for row in rows if row.get("codec_type") == kind
                  and not row.get("disposition", {}).get("attached_pic")]
    if index is not None:
        candidates = [row for row in candidates if _index(row) == index]
    if len(candidates) == 1:
        return candidates[0]
    defaults = [row for row in candidates if row.get("disposition", {}).get("default") == 1]
    return defaults[0] if len(defaults) == 1 and index is None else None


def _video_codec(row):
    if (row.get("codec_name") != "h264" or row.get("pix_fmt") != "yuv420p"
            or not isinstance(row.get("profile"), str) or row["profile"] not in _PROFILE
            or type(row.get("level")) is not int
            or row["level"] not in _LEVELS):
        return None
    width, height = row.get("width"), row.get("height")
    if (type(width) is not int or type(height) is not int
            or not 0 < width <= 1920 or not 0 < height <= 1080):
        return None
    return "avc1." + _PROFILE[row["profile"]] + f"{row['level']:02x}"


def _audio_codec(row):
    return ("mp4a.40.2" if row.get("codec_name") == "aac"
            and row.get("profile") == "LC" and type(row.get("channels")) is int
            and 1 <= row["channels"] <= 2 else None)


def _pairs(facts, kind, video_index, audio_index):
    """Selected (video, audio) stream rows, or None when the evidence is unusable."""
    if not isinstance(facts, dict) or not isinstance(facts.get("streams"), list):
        return None
    rows = facts["streams"]
    if not 1 <= len(rows) <= 128 or any(not isinstance(row, dict)
            or not isinstance(row.get("disposition", {}), dict) for row in rows):
        return None
    indices = [_index(row) for row in rows]
    if None in indices or len(set(indices)) != len(indices):
        return None
    video = _selected(rows, "video", video_index) if kind == "video" else None
    audio = _selected(rows, "audio", audio_index)
    if kind == "video" and video is None:
        return None
    if audio is None and (kind == "audio" or audio_index is not None
                          or any(row.get("codec_type") == "audio" for row in rows)):
        return None
    return video, audio


def profile_mime(facts, kind, *, video_index=None, audio_index=None):
    """The exact MIME+codec string a lossless copy of these tracks would produce.

    ``None`` means at least one selected stream cannot be copied into the
    prepared browser profile, so no lossless result may be claimed (#5030).
    """
    if kind not in {"audio", "video"}:
        raise ValueError("unknown local media kind")
    pair = _pairs(facts, kind, video_index, audio_index)
    if pair is None:
        return None
    video, audio = pair
    codecs = []
    if video is not None:
        codec = _video_codec(video)
        if codec is None:
            return None
        codecs.append(codec)
    if audio is not None:
        codec = _audio_codec(audio)
        if codec is None:
            return None
        codecs.append(codec)
    return (("video/mp4" if kind == "video" else "audio/mp4")
            + '; codecs="' + ", ".join(codecs) + '"')


def choose(facts, kind, *, supported=(), native_confirmed=False,
           video_index=None, audio_index=None, transcode_available=True):
    """Choose direct, remux, transcode or unavailable, without file I/O.

    Supported contains positive browser canPlayType responses to explicit
    MIME+codec strings; never infer codec support from container MIME alone.
    Native confirmation is supplied only for a known-compatible playback path.
    A remux is a selected-track profile, not a full multi-track archive.
    """
    if kind not in {"audio", "video"}:
        raise ValueError("unknown local media kind")
    for index in (video_index, audio_index):
        if index is not None and (type(index) is not int or not 0 <= index <= 65535):
            raise ValueError("invalid selected track")
    if kind == "audio" and video_index is not None:
        raise ValueError("audio playback has no selected video track")
    if native_confirmed is True and video_index is None and audio_index is None:
        return Route("direct")
    fallback = Route("transcode" if transcode_available is True else "unavailable",
                     video_index, audio_index)
    mime = profile_mime(facts, kind, video_index=video_index, audio_index=audio_index)
    if (mime is None or not isinstance(supported, (tuple, list, set, frozenset))
            or mime not in supported):
        return fallback
    video, audio = _pairs(facts, kind, video_index, audio_index)
    return Route("remux", _index(video) if video is not None else None,
                 _index(audio) if audio is not None else None, mime)


def select_args(route, kind):
    """Explicit selected-stream mapping when the result must be re-encoded.

    The copy path keeps every selected packet; this path keeps the same chosen
    streams while a bounded transcode makes them playable locally (#5030).
    """
    if not isinstance(route, Route) or route.mode != "transcode" or kind not in {"audio", "video"}:
        raise ValueError("invalid transcode route")
    video, audio = route.video_index, route.audio_index
    for index in (video, audio):
        if index is not None and (type(index) is not int or not 0 <= index <= 65535):
            raise ValueError("invalid transcode stream index")
    if ((kind == "audio" and (video is not None or audio is None))
            or (kind == "video" and video is None)
            or (video is not None and video == audio)):
        raise ValueError("invalid transcode stream selection")
    args = []
    for index in (video, audio):
        if index is not None:
            args += ["-map", f"0:{index}" + ("?" if index == audio else "")]
    return args


def copy_args(route, kind):
    """Explicit selected-stream mapping for an internal remux receipt."""
    if not isinstance(route, Route) or route.mode != "remux" or kind not in {"audio", "video"}:
        raise ValueError("invalid remux route")
    video, audio = route.video_index, route.audio_index
    for index in (video, audio):
        if index is not None and (type(index) is not int or not 0 <= index <= 65535):
            raise ValueError("invalid remux stream index")
    if ((kind == "audio" and (video is not None or audio is None))
            or (kind == "video" and video is None)
            or (video is not None and video == audio)):
        raise ValueError("invalid remux stream selection")
    args = []
    for index in (video, audio):
        if index is not None:
            args += ["-map", f"0:{index}"]
    return args + ["-c", "copy"]
