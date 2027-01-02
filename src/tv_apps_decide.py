"""Can this app play this file as it is, and if not, what must change?

Pure: a described file (``tv_apps_media.Media``) and the app's PlaybackInfo request in, a
``Decision`` out. The rules were found by asking the reference server the same questions; the
recorded answers are in the tests.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import language_prefs
from tv_apps_media import Media, Track

ENCODE_VIDEO = ("h264",)                        # what this computer can make while the film plays
ENCODE_AUDIO = ("aac", "mp3", "ac3", "opus", "flac")
HLS_VIDEO = {"ts": ("h264", "hevc", "mpeg2video"), "mp4": ("h264", "hevc", "av1", "vp9")}
HLS_AUDIO = {"ts": ("aac", "mp3", "mp2", "ac3", "eac3", "dts"), "mp4": ("aac", "mp3", "ac3", "eac3", "opus", "flac", "alac")}
SAME_CODEC = {"h265": "hevc", "avc": "h264", "dca": "dts", "mpeg2": "mpeg2video", "srt": "subrip", "vtt": "webvtt",
              "pgs": "pgssub", "sup": "pgssub", "hdmv_pgs_subtitle": "pgssub", "dvd_subtitle": "dvdsub", "dvb_subtitle": "dvbsub"}
SAME_CONTAINER = {"matroska": "mkv", "mpegts": "ts", "m2ts": "ts", "mts": "ts"}
MP4_FAMILY = frozenset({"mp4", "m4v", "mov", "m4a", "3gp", "3g2", "mj2"})      # one reader, one answer
SIMPLE_TEXT = frozenset({"subrip", "webvtt"})   # what any text subtitle can be turned into
PLENTY = 10**10
# Kodi draws every kind of picture subtitle inside a film, but its apps leave broadcast ones out of their profile. Converted
# for those, the film showed none at all: the app then takes the choice of subtitle out of the address it was given.
KODI_DRAWS = [{"Format": name, "Method": "Embed"} for name in ("pgssub", "dvdsub", "dvbsub")]

# Property -> why playing it as it is fails. A property missing here is never a reason to convert.
REASONS = {
    "VideoProfile": "VideoProfileNotSupported", "VideoLevel": "VideoLevelNotSupported",
    "Width": "VideoResolutionNotSupported", "Height": "VideoResolutionNotSupported",
    "VideoBitDepth": "VideoBitDepthNotSupported", "VideoFramerate": "VideoFramerateNotSupported",
    "RefFrames": "RefFramesNotSupported", "IsAnamorphic": "AnamorphicVideoNotSupported",
    "IsInterlaced": "InterlacedVideoNotSupported", "VideoBitrate": "VideoBitrateNotSupported",
    "VideoRangeType": "VideoRangeTypeNotSupported", "VideoCodecTag": "VideoCodecTagNotSupported",
    "AudioChannels": "AudioChannelsNotSupported", "AudioProfile": "AudioProfileNotSupported",
    "AudioSampleRate": "AudioSampleRateNotSupported", "AudioBitDepth": "AudioBitDepthNotSupported",
    "AudioBitrate": "AudioBitrateNotSupported", "IsSecondaryAudio": "SecondaryAudioNotSupported",
    "NumStreams": "StreamCountExceedsLimit",
}


@dataclass
class Decision:
    direct: bool = False
    audio: Track | None = None
    subtitle: Track | None = None
    reasons: list[str] = field(default_factory=list)
    target: dict[str, Any] | None = None        # the app's TranscodingProfile to convert to
    copy_video: bool = False
    copy_audio: bool = False
    bitrate: int = PLENTY                       # the most the app takes in all
    limits: dict[str, int] = field(default_factory=dict)       # Width, Height, VideoFramerate, VideoBitrate, AudioChannels
    delivery: dict[int, tuple[str, str]] = field(default_factory=dict)     # subtitle index -> (method, format)


def codec(name: object) -> str:
    low = str(name or "").strip().lower()
    return SAME_CODEC.get(low, low)


def listed(allowed: object, value: str) -> bool:
    """An app's comma list: empty means anything, a leading minus means anything but."""
    text = str(allowed or "").strip().lower()
    if not text:
        return True
    names = {codec(part) for part in re.split(r"[,|]", text.lstrip("-")) if part.strip()}
    return (codec(value) in names) != text.startswith("-")


def holds(allowed: object, container: str) -> bool:
    text = str(allowed or "").strip().lower()
    if not text:
        return True
    names = {SAME_CONTAINER.get(p.strip(), p.strip()) for p in text.lstrip("-").split(",") if p.strip()}
    family = MP4_FAMILY if container in MP4_FAMILY else frozenset({"mkv", "webm"}) & {container}
    return bool(names & (family | {container})) != text.startswith("-")


def _rows(profile: dict, name: str) -> list[dict]:
    rows = profile.get(name)
    return [row for row in rows if isinstance(row, dict)][:256] if isinstance(rows, list) else []


def _whole(value: object, default: int = 0) -> int:
    try:
        return int(float(str(value)))
    except (ValueError, OverflowError):
        return default


def _facts(media: Media, video: Track | None, audio: Track | None) -> dict[str, Any]:
    seen: dict[str, Any] = {"NumStreams": len([t for t in media.tracks if t.beside is None])}
    if video:
        info = video.info
        seen.update({"Width": info.get("Width"), "Height": info.get("Height"), "VideoBitDepth": info.get("BitDepth"),
                     "VideoBitrate": info.get("BitRate"), "VideoFramerate": info.get("ReferenceFrameRate"),
                     "VideoLevel": info.get("Level"), "VideoProfile": info.get("Profile"),
                     "IsAnamorphic": info.get("IsAnamorphic"), "RefFrames": info.get("RefFrames"),
                     "VideoCodecTag": info.get("CodecTag"), "IsInterlaced": info.get("IsInterlaced"),
                     "VideoRangeType": info.get("VideoRangeType")})
    if audio:
        first = media.first("Audio")
        seen.update({"AudioChannels": audio.info.get("Channels"), "AudioBitrate": audio.info.get("BitRate"),
                     "AudioProfile": audio.info.get("Profile"), "AudioSampleRate": audio.info.get("SampleRate"),
                     "IsSecondaryAudio": first is not None and audio.index != first.index})
    return seen


def meets(condition: dict, seen: dict[str, Any]) -> bool:
    """One ProfileCondition. A fact nobody knows fails only when the app says it must be known."""
    have, want = seen.get(str(condition.get("Property"))), str(condition.get("Value") or "")
    rule = condition.get("Condition")
    if have is None or have == "" or not want:
        return not condition.get("IsRequired")
    if rule in ("LessThanEqual", "GreaterThanEqual"):
        try:
            return float(have) <= float(want) if rule == "LessThanEqual" else float(have) >= float(want)
        except ValueError:
            return True
    clean = str(have).lower().replace(" ", "")
    if rule == "EqualsAny":
        return clean in {part.strip().lower().replace(" ", "") for part in want.split("|")}
    try:
        same = float(have) == float(want) if not isinstance(have, bool) else clean == want.lower()
    except ValueError:
        same = clean == want.lower().replace(" ", "")
    return same != (rule == "NotEquals")


def _failures(rows: list[dict], kinds: tuple[str, ...], codec_name: str, container: str,
              seen: dict[str, Any]) -> list[dict]:
    """Conditions this file breaks among the app's codec or container profiles."""
    broken = []
    for row in rows:
        if row.get("Type") not in kinds or not listed(row.get("Codec"), codec_name) \
                or not holds(row.get("Container"), container):
            continue
        if all(meets(c, seen) for c in _rows(row, "ApplyConditions")):
            broken += [c for c in _rows(row, "Conditions") if not meets(c, seen)]
    return broken


# -- which tracks play when nobody chose ------------------------------------------
def usual_audio(tracks: Sequence[Track], wishes: dict[str, Any]) -> Track | None:
    """The language set in the app, unless the file's own default is to win. By what the reference server answers."""
    first = next((t for t in tracks if t.info["IsDefault"]), None)
    liked = language_prefs.normalize(str(wishes.get("AudioLanguagePreference") or ""))
    if first is None or wishes.get("PlayDefaultAudioTrack") is False:
        first = next((t for t in tracks if liked and _speaks(t, liked)), first)
    return first or next(iter(tracks), None)


def _speaks(track: Track, language: str) -> bool:
    return not language or language_prefs.normalize(str(track.info.get("Language") or "")) == language


def usual_subtitle(tracks: Sequence[Track], audio: Track | None, wishes: dict[str, Any]) -> Track | None:
    """By the app's subtitle mode and language, or the file's own flags. By what the reference server answers."""
    mode, liked = wishes.get("SubtitleMode"), language_prefs.normalize(str(wishes.get("SubtitleLanguagePreference") or ""))
    if mode == "None":
        return None
    forced = [t for t in tracks if t.info["IsForced"]]
    if mode not in ("Always", "Smart", "OnlyForced"):
        flagged = [t for t in tracks if t.info["IsDefault"]]
        return min(flagged, key=lambda t: not (_speaks(t, liked) and not t.info["IsForced"]), default=None) \
            or next(iter(forced), None)
    understood = mode == "Smart" and bool(liked) and audio is not None and _speaks(audio, liked)
    those = [t for t in (forced if mode == "OnlyForced" or understood else tracks) if _speaks(t, liked)]
    if not those and (mode != "Smart" or understood):
        those = [t for t in forced if not t.info.get("Language")]       # signs and foreign lines, most likely
    return min(those, key=lambda t: (t.info["IsForced"], not t.info["IsDefault"]), default=None)


def _why(broken: list[dict]) -> list[str]:
    return [REASONS[c["Property"]] for c in broken if c.get("Property") in REASONS]


def _subtitle_way(rows: list[dict], track: Track, *, embed: bool, hls: bool) -> tuple[str, str]:
    """How the app gets this track: (method, format). ``Encode`` means drawn into the picture."""
    names = codec(track.codec)
    for method in ("Embed", "External", "Hls"):
        if (method == "Embed" and (not embed or track.beside)) or (method == "Hls" and not hls):
            continue
        offers = [str(r.get("Format") or "").lower() for r in rows if r.get("Method") == method]
        exact = next((o for o in offers if codec(o) == names), "")
        easy = next((o for o in offers if track.text and codec(o) in SIMPLE_TEXT), "")
        if (exact or easy) and (track.text or method == "Embed" or (method == "External" and names == "pgssub")):
            return method, exact or easy
    return "Encode", ""


def _direct(profile: dict, kind: str, media: Media, video: Track | None, audio: Track | None) -> list[str]:
    """What stops the closest DirectPlayProfile, most stubborn part first."""
    container = str(media.source["Container"])
    closest: list[str] | None = None
    cost = 0
    for row in _rows(profile, "DirectPlayProfiles"):
        if row.get("Type") != kind:
            continue
        wrong = []
        if not holds(row.get("Container"), container):
            wrong.append((4, "ContainerNotSupported"))
        if video and not listed(row.get("VideoCodec"), video.codec):
            wrong.append((2, "VideoCodecNotSupported"))
        if audio and not listed(row.get("AudioCodec"), audio.codec):
            wrong.append((1, "AudioCodecNotSupported"))
        # The reference names the profile whose worst fault is mildest, not the one with fewest faults.
        weight = sum(w for w, _name in wrong)
        if closest is None or weight < cost:
            closest, cost = [name for _w, name in wrong], weight
    return ["ContainerNotSupported"] if closest is None else closest


def _target(profile: dict, kind: str, video: Track | None, audio: Track | None, *,
            video_ok: bool, audio_ok: bool) -> tuple[dict | None, bool, bool]:
    """The TranscodingProfile that keeps the most of the original, and which streams it keeps."""
    best: tuple[int, dict | None, bool, bool] = (-1, None, False, False)
    for row in _rows(profile, "TranscodingProfiles"):
        hls = str(row.get("Protocol") or "http").lower() == "hls"
        container = str(row.get("Container") or "ts").lower().split(",")[0]
        if row.get("Type") != kind or row.get("Context") == "Static" or (hls and container not in HLS_VIDEO):
            continue
        if hls and row.get("VideoCodec") and video and not any(
                listed(row["VideoCodec"], name) for name in (*ENCODE_VIDEO, video.codec)):
            continue
        copies_video = bool(video and video_ok and listed(row.get("VideoCodec"), video.codec)
                            and (not hls or video.codec in HLS_VIDEO[container]))
        if video and not copies_video and not any(listed(row.get("VideoCodec"), name) for name in ENCODE_VIDEO):
            continue
        most = _whole(row.get("MaxAudioChannels"))
        copies_audio = bool(audio and audio_ok and listed(row.get("AudioCodec"), audio.codec)
                            and (not hls or audio.codec in HLS_AUDIO[container])
                            and (not most or audio.info.get("Channels", 0) <= most))
        if audio and not copies_audio and not any(listed(row.get("AudioCodec"), name) for name in ENCODE_AUDIO):
            continue
        score = 2 * copies_video + copies_audio
        if score > best[0]:
            best = (score, row, copies_video, copies_audio)
    return best[1:]


def decide(media: Media, body: dict[str, Any], audio_index: int | None = None,
           subtitle_index: int | None = None) -> Decision:
    """``body`` is the app's PlaybackInfo request; the indexes are the streams to play."""
    video = media.first("Video")
    audio = media.track(audio_index, "Audio") or media.track(media.source.get("DefaultAudioStreamIndex"), "Audio")
    subtitle = media.track(subtitle_index, "Subtitle")
    found = Decision(audio=audio, subtitle=subtitle)
    profile = body.get("DeviceProfile")
    if not isinstance(profile, dict):
        found.direct = body.get("EnableDirectPlay") is not False
        return found
    kind = "Video" if video else "Audio"
    found.bitrate = _whole(body.get("MaxStreamingBitrate")) or _whole(profile.get("MaxStreamingBitrate")) or PLENTY
    seen, container = _facts(media, video, audio), str(media.source["Container"])
    reasons = _direct(profile, kind, media, video, audio)
    codecs = _rows(profile, "CodecProfiles")
    # A codec the app cannot play at all has no further faults worth naming.
    bad_video = _failures(codecs, ("Video",), video.codec, container, seen) \
        if video and "VideoCodecNotSupported" not in reasons else []
    bad_audio = _failures(codecs, ("VideoAudio",) if video else ("Audio",), audio.codec, container, seen) \
        if audio and "AudioCodecNotSupported" not in reasons else []
    bad_file = _failures(_rows(profile, "ContainerProfiles"), (kind,), "", container, seen)
    reasons += _why(bad_video) + _why(bad_audio) + _why(bad_file)
    too_big = _whole(media.source.get("Bitrate")) > found.bitrate
    if too_big:
        reasons.append("ContainerBitrateExceedsLimit")
    rows = _rows(profile, "SubtitleProfiles") + (KODI_DRAWS if profile.get("Name") == "Kodi" else [])
    if subtitle and _subtitle_way(rows, subtitle, embed=True, hls=False)[0] == "Encode":
        reasons.append("SubtitleCodecNotSupported")
    if not reasons and body.get("EnableDirectPlay") is False:
        reasons.append("DirectPlayError")
    found.direct = not reasons
    if not found.direct:
        _convert(found, profile, kind, body, video, bool(_why(bad_video)) or too_big, bool(_why(bad_audio)), reasons, rows)
    for broken in bad_video + bad_audio:
        if broken.get("Condition") == "LessThanEqual" and _whole(broken.get("Value")) > 0:
            name = str(broken["Property"])
            found.limits[name] = min(_whole(broken["Value"]), found.limits.get(name, PLENTY))
    converting = not found.direct and found.target is not None
    hls = converting and str((found.target or {}).get("Protocol") or "").lower() == "hls"
    for track in media.tracks:
        if track.kind == "Subtitle":
            found.delivery[track.index] = _subtitle_way(rows, track, embed=not converting, hls=hls)
    found.reasons = [r for r in dict.fromkeys(reasons)]
    return found


def _convert(found: Decision, profile: dict, kind: str, body: dict, video: Track | None, bad_video: bool,
             bad_audio: bool, reasons: list[str], subtitle_rows: list[dict]) -> None:
    audio = found.audio
    target, copy_video, copy_audio = _target(profile, kind, video, audio, video_ok=not bad_video, audio_ok=not bad_audio)
    if target is None or body.get("EnableTranscoding") is False:
        return
    found.target = target
    hls = str(target.get("Protocol") or "http").lower() == "hls"
    drawn = bool(found.subtitle and _subtitle_way(subtitle_rows, found.subtitle, embed=False, hls=hls)[0] == "Encode")
    found.copy_video = copy_video and not drawn and body.get("AllowVideoStreamCopy") is not False
    found.copy_audio = copy_audio and body.get("AllowAudioStreamCopy") is not False
    # What only the conversion runs into is a reason too, as the reference server tells it.
    if video and not listed(target.get("VideoCodec"), video.codec):
        reasons.append("VideoCodecNotSupported")
    if audio and not listed(target.get("AudioCodec"), audio.codec):
        reasons.append("AudioCodecNotSupported")
    most = [n for n in (_whole(target.get("MaxAudioChannels")), _whole(body.get("MaxAudioChannels"))) if n > 0]
    if most:
        found.limits["AudioChannels"] = min(most)
        if audio and listed(target.get("AudioCodec"), audio.codec) and audio.info.get("Channels", 0) > min(most):
            reasons.append("AudioChannelsNotSupported")
            found.copy_audio = False
