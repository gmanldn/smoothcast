"""What a film is made of, in the words the Jellyfin apps use (MediaSourceInfo, MediaStream).

Lists are described from the facts the library index already keeps; ``deep=True`` runs one cached
probe for the details playback decisions need. Both number the streams the same way: subtitle files
beside the film first, then the file's own streams, as the reference server does.
"""
from __future__ import annotations

import collections
import re
import itertools
import contextlib
import hashlib
import json
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import font_attachments
import language_prefs
import library_index_v2
import media_probe_facts
import media_probe_runner
import media_tools
import sidecar_subtitles
import subtitle_search
from tv_apps_library import Item

TICKS = 10_000_000
MAX_CHAPTERS = 1000
MAX_PROBES = 512                                # remembered deep probes
PROBE_SECONDS = 20
MAX_SIDECARS = 64
TEXT_SUBTITLES = frozenset({"subrip", "srt", "ass", "ssa", "webvtt", "vtt", "mov_text", "text", "ttml", "subviewer",
                            "microdvd", "sami", "realtext", "jacosub", "mpl2", "pjs", "stl", "vplayer"})
SIDECAR_CODECS = {".srt": "subrip", ".vtt": "webvtt", ".ass": "ass", ".ssa": "ssa", ".sup": "PGSSUB", ".idx": "DVDSUB"}
PICTURE_FILES = frozenset({".sup", ".idx"})      # the room's own scan of a Subs folder leaves these out
MAX_INDEX_FILE = 4 * 1024 * 1024
# What ffprobe calls it, then the name the apps know.
CODEC_NAMES = {"hdmv_pgs_subtitle": "PGSSUB", "dvd_subtitle": "DVDSUB", "dvb_subtitle": "DVBSUB"}
AUDIO_TITLES = {"ac3": "Dolby Digital", "eac3": "Dolby Digital+", "truehd": "Dolby TrueHD"}
MADE_UP_TITLES = frozenset({"soundhandler", "videohandler", "subtitlehandler"})
CONTAINERS = {"matroska": "mkv", "mpegts": "ts", "asf": "wmv"}
PICTURE_SIZES = ((256, 144, "144p"), (426, 240, "240p"), (640, 360, "360p"), (854, 480, "480p"), (960, 544, "540p"),
                 (1024, 576, "576p"), (1280, 962, "720p"), (1920, 1440, "1080p"), (4096, 3072, "4K"),
                 (8192, 6144, "8K"))
SHAPES = ((4 / 3, "4:3"), (16 / 9, "16:9"), (1.85, "1.85:1"), (2.35, "2.35:1"), (2.4, "2.40:1"))


@dataclass(frozen=True)
class Track:
    """One stream as an app sees it, and where its bytes are."""
    index: int                                  # the number apps use
    kind: str                                   # Video, Audio, Subtitle or EmbeddedImage
    codec: str
    info: dict[str, Any]                        # the MediaStream sent to apps
    inside: int = -1                            # ffmpeg's stream number in the film; -1 for a file beside it
    beside: Path | None = None

    @property
    def text(self) -> bool:
        return self.codec.lower() in TEXT_SUBTITLES


@dataclass(frozen=True)
class Media:
    path: Path | None
    source: dict[str, Any]                      # MediaSourceInfo with MediaStreams
    tracks: tuple[Track, ...] = ()
    duration: float = 0.0
    facts: dict[str, Any] = field(default_factory=dict)

    def track(self, index: int | None, kind: str = "") -> Track | None:
        return next((t for t in self.tracks if t.index == index and (not kind or t.kind == kind)), None)

    def first(self, kind: str) -> Track | None:
        return next((t for t in self.tracks if t.kind == kind), None)


class _Probes:
    """Deep probes by file identity, so a replaced film is looked at again."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._known: collections.OrderedDict[tuple, dict] = collections.OrderedDict()

    def get(self, path: Path, *, run: bool) -> dict | None:
        try:
            seen = path.stat()
        except OSError:
            return None
        key = (str(path), seen.st_size, seen.st_mtime_ns)
        with self._lock:
            if key in self._known:
                self._known.move_to_end(key)
                return self._known[key]
        if not run:
            return None
        found = _probe(path)
        if found:
            with self._lock:
                self._known[key] = found
                while len(self._known) > MAX_PROBES:
                    self._known.popitem(last=False)
        return found


_PROBES = _Probes()


def _begins(stream: dict[str, Any]) -> float | None:
    try:
        return float(str(stream.get("start_time")))
    except ValueError:
        return None


def zero(facts: dict[str, Any]) -> float | None:
    """What a broadcast's or disc's own clock says when the film begins: at its picture or first sound, whichever track."""
    streams = [s for s in facts.get("streams") or () if s.get("codec_type") in ("video", "audio")]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    return min((at for s in streams if (s is video or s["codec_type"] == "audio") and (at := _begins(s)) is not None), default=None)


def clock(film: Path) -> float | None:
    """``zero`` of a file nobody has looked at yet."""
    return zero(_PROBES.get(film, run=True) or {})


def words_first(media: Media, track: Track) -> float:
    """Seconds this subtitle begins before the film does: FFmpeg counts a broadcast from its first stream in use, so from there."""
    film = zero(media.facts) if media.facts.get("format_name") in ("mpegts", "mpeg") else None
    words = next((_begins(s) for s in media.facts.get("streams") or () if s.get("index") == track.inside), None)
    return max(0.0, film - words) if film is not None and words is not None else 0.0


def _probe(path: Path) -> dict | None:
    args = [media_tools.resolve_media_tool("ffprobe"), "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", "-show_chapters", str(path)]
    try:
        result = media_probe_runner._ffprobe_cancellable(args, threading.Event(), timeout=PROBE_SECONDS)
        data = json.loads(result.stdout) if result.returncode == 0 else None
        if not isinstance(data, dict):
            return None
        media_probe_runner.check_json_shape(data)
        media_probe_runner.check_index(data)
    except (OSError, media_probe_runner.StreamError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
        return None
    layout, streams, marks = data.get("format"), data.get("streams"), data.get("chapters")
    return {**(layout if isinstance(layout, dict) else {}),
            "streams": [s for s in streams if isinstance(s, dict)][:media_probe_facts.MAX_TRACKS]
            if isinstance(streams, list) else [],
            "chapters": marks[:MAX_CHAPTERS] if isinstance(marks, list) else []}


def _number(value: object) -> float:
    try:
        number = float(str(value))
    except ValueError:
        return 0.0
    return number if 0 < number < 1e15 else 0.0


def _rate(value: object) -> float | None:
    rate = media_probe_facts._fps(value)
    return round(rate, 6) if rate else None


def language_name(code: str) -> str:
    """The English word: the first long plain alias in the house's own language table."""
    words = language_prefs._LANGUAGES.get(code, "").split()
    return next((w.title() for w in words if len(w) > 3 and w.isascii()), code)


def sidecars(film: Path) -> list[Path]:
    """Every subtitle file that belongs to the film, in an order that does not change between calls."""
    stem = film.stem.casefold()
    found: list[Path] = []
    folders: list[Path] = []
    films = 0
    complete = True
    try:
        with os.scandir(film.parent) as entries:
            for seen, entry in enumerate(entries):
                if seen >= subtitle_search.MAX_ENTRIES:
                    complete = False
                    break
                name, suffix = os.path.splitext(entry.name)
                suffix = suffix.lower()
                if suffix in SIDECAR_CODECS:
                    if subtitle_search._matches(name.casefold(), stem) and entry.is_file(follow_symlinks=False):
                        found.append(Path(entry.path))
                elif suffix in library_index_v2.VIDEO_EXT:
                    films += 1
                elif entry.name.casefold() in sidecar_subtitles.SIBLING_FOLDERS and entry.is_dir(follow_symlinks=False):
                    folders.append(Path(entry.path))
    except OSError:
        return []
    # Loose filenames are safe only after the entire parent was checked.
    loose = complete and films <= 1
    for folder in folders:
        found += sidecar_subtitles.folder_sidecars(folder, stem, loose) + _pictures(folder, stem, loose)
    return sorted(found, key=lambda p: (p.parent != film.parent, p.name.casefold(), str(p)))[:MAX_SIDECARS]


def _pictures(folder: Path, stem: str, loose: bool, *, nested: bool = True) -> list[Path]:
    """Picture subtitles in a Subs folder, found by the rules of ``sidecar_subtitles.folder_sidecars``."""
    found: list[Path] = []
    with contextlib.suppress(OSError), os.scandir(folder) as entries:
        for entry in itertools.islice(entries, subtitle_search.MAX_ENTRIES):
            name, suffix = os.path.splitext(entry.name)
            if entry.is_dir(follow_symlinks=False):
                if nested and entry.name.casefold() == stem:
                    found += _pictures(Path(entry.path), stem, True, nested=False)
            elif suffix.lower() in PICTURE_FILES and entry.is_file(follow_symlinks=False) \
                    and (loose or subtitle_search._matches(name.casefold(), stem)):
                found.append(Path(entry.path))
    return found


def vobsub_pictures(index: Path) -> Path | None:
    """The .sub file a VobSub index speaks of, however either name is capitalised."""
    try:
        with os.scandir(index.parent) as entries:
            return next((Path(e.path) for e in itertools.islice(entries, subtitle_search.MAX_ENTRIES)
                         if e.name.casefold() == f"{index.stem}.sub".casefold() and e.is_file(follow_symlinks=False)), None)
    except OSError:
        return None


def _vobsub_languages(path: Path) -> tuple[list[str], int]:
    """The languages in a VobSub index, in the order FFmpeg numbers them, and which one is on by default."""
    try:
        if vobsub_pictures(path) is None:
            return [], 0                        # the index alone holds no pictures
        with open(path, "rb") as film:
            text = film.read(MAX_INDEX_FILE).decode("latin-1")
    except OSError:
        return [], 0
    on = re.search(r"^langidx:\s*(\d+)", text, re.MULTILINE)
    return re.findall(r"^id:\s*([a-zA-Z-]*)", text, re.MULTILINE)[:MAX_SIDECARS], int(on[1][:4]) if on else 0


def _container(names: str, path: Path | None) -> str:
    known = [part for part in names.split(",") if part]
    suffix = path.suffix.lower().lstrip(".") if path else ""
    if suffix in known:
        return suffix
    return CONTAINERS.get(known[0], known[0]) if known else suffix


def _subtitle_info(index: int, codec: str, language: str, title: str, *, default: bool, forced: bool,
                   impaired: bool, external: bool) -> dict[str, Any]:
    words = [title, language_name(language) if language else "" if title else "Undefined",
             "Default" if default else "", "Forced" if forced else "", "Hearing Impaired" if impaired else "",
             codec.upper(), "External" if external else ""]
    text = codec.lower() in TEXT_SUBTITLES
    return {**_common(index, "Subtitle", codec, language, title, default, forced), "IsHearingImpaired": impaired,
            "LocalizedUndefined": "Undefined", "LocalizedForced": "Forced",
            "LocalizedHearingImpaired": "Hearing Impaired", **_words(language, "Default", "External"),
            "DisplayTitle": _title(words), "IsExternal": external, "IsTextSubtitleStream": text,
            "SupportsExternalStream": text or codec in ("PGSSUB", "DVDSUB")}


def _common(index: int, kind: str, codec: str, language: str, title: str, default: bool, forced: bool) -> dict[str, Any]:
    info: dict[str, Any] = {"Index": index, "Type": kind, "Codec": codec, "IsDefault": default, "IsForced": forced,
                            "IsHearingImpaired": False, "IsOriginal": False, "IsInterlaced": False, "IsExternal": False,
                            "IsTextSubtitleStream": False, "SupportsExternalStream": False,
                            "VideoRange": "Unknown", "VideoRangeType": "Unknown", "AudioSpatialFormat": "None"}
    if language:
        info["Language"] = language
    if title:
        info["Title"] = title
    return info


def _words(language: str, *names: str) -> dict[str, str]:
    """The apps show these as they are; the reference server sends them for sound and subtitles."""
    words = {f"Localized{name}": name for name in names}
    return {**words, "LocalizedLanguage": language_name(language)} if language else words


def _title(words: list[str]) -> str:
    """A name already said in the stream's own title is not said again."""
    first = words[0]
    return " - ".join(([first] if first else []) + [w for w in words[1:] if w and w.casefold() not in first.casefold()])


def _range_type(stream: dict) -> str:
    dolby = next((d for d in stream.get("side_data_list") or () if isinstance(d, dict) and "dv_profile" in d), None)
    if dolby:
        profile, base = dolby.get("dv_profile"), dolby.get("dv_bl_signal_compatibility_id")
        if profile == 7:
            return "DOVIWithEL"
        with_base = {"1": "DOVIWithHDR10", "4": "DOVIWithHLG", "2": "DOVIWithSDR"}
        return with_base.get(str(base), "DOVI")
    return {"smpte2084": "HDR10", "arib-std-b67": "HLG"}.get(str(stream.get("color_transfer") or ""), "SDR")


def _video_info(info: dict, stream: dict, bitrate: int) -> None:
    width, height = int(_number(stream.get("width"))), int(_number(stream.get("height")))
    pixels = str(stream.get("pix_fmt") or "")
    depth = int(_number(stream.get("bits_per_raw_sample"))) or (12 if "12" in pixels else 10 if "10" in pixels else 8)
    ranged = _range_type(stream)
    interlaced = str(stream.get("field_order") or "progressive") not in ("progressive", "unknown")
    label = next((name for w, h, name in PICTURE_SIZES if width <= w and height <= h), "") if width else ""
    if interlaced:
        label = label.replace("p", "i")
    info.update({"Width": width, "Height": height, "BitDepth": depth, "IsInterlaced": interlaced, "PixelFormat": pixels,
                 "VideoRangeType": ranged, "VideoRange": "SDR" if ranged == "SDR" else "HDR",
                 "DisplayTitle": " ".join(w for w in (label, info["Codec"].upper(), ranged) if w)})
    sample = str(stream.get("sample_aspect_ratio") or "1:1").split(":")
    stretch = _number(sample[0]) / _number(sample[-1]) if _number(sample[-1]) else 0
    info["IsAnamorphic"] = bool(stretch) and abs(stretch - 1) > 0.01
    if width and height:
        shape = width / height * (stretch or 1)
        near = min(SHAPES, key=lambda known: abs(known[0] - shape))
        info["AspectRatio"] = near[1] if abs(near[0] - shape) < 0.03 else f"{shape:.2f}:1"
    if bitrate:
        info["BitRate"] = bitrate
    if stream.get("refs"):
        info["RefFrames"] = int(_number(stream["refs"]))
    if info["Codec"] == "h264" and stream.get("is_avc"):
        info["IsAVC"] = str(stream["is_avc"]) == "true"
        info["NalLengthSize"] = str(stream.get("nal_length_size", "0"))
    average, real = _rate(stream.get("avg_frame_rate")), _rate(stream.get("r_frame_rate"))
    for name, value in (("AverageFrameRate", average), ("RealFrameRate", real or average),
                        ("ReferenceFrameRate", average or real)):
        if value:
            info[name] = value
    for name, key in (("ColorSpace", "color_space"), ("ColorTransfer", "color_transfer"),
                      ("ColorPrimaries", "color_primaries")):
        if stream.get(key) and stream[key] != "unknown":
            info[name] = stream[key]


def _audio_info(info: dict, stream: dict, language: str, title: str) -> None:
    channels = int(_number(stream.get("channels")))
    layout = str(stream.get("channel_layout") or "").split("(")[0] or {1: "mono", 2: "stereo"}.get(channels, "")
    codec, profile = info["Codec"], str(stream.get("profile") or "")
    named = AUDIO_TITLES.get(codec) or (profile if codec == "dts" and profile else codec.upper())
    info.update({"Channels": channels, "ChannelLayout": layout, "SampleRate": int(_number(stream.get("sample_rate"))),
                 **_words(language, "Default", "External", "Original")})
    if _number(stream.get("bit_rate")):
        info["BitRate"] = int(_number(stream["bit_rate"]))
    if "atmos" in profile.lower():
        info["AudioSpatialFormat"] = "DolbyAtmos"
    elif "dts:x" in profile.lower():
        info["AudioSpatialFormat"] = "DTSX"
    shown = layout.title() if layout in ("mono", "stereo") else layout
    info["DisplayTitle"] = _title([title, language_name(language) if language else "", named, shown,
                                   "Default" if info["IsDefault"] else ""])


def _track(index: int, stream: dict, spare: int) -> Track | None:
    kind = {"video": "Video", "audio": "Audio", "subtitle": "Subtitle"}.get(str(stream.get("codec_type")))
    if kind is None:
        return None
    raw_flags, raw_tags = stream.get("disposition"), stream.get("tags")
    flags: dict = raw_flags if isinstance(raw_flags, dict) else {}
    tags = {str(k).lower(): str(v) for k, v in raw_tags.items()} if isinstance(raw_tags, dict) else {}
    codec = str(stream.get("codec_name") or "")
    codec = CODEC_NAMES.get(codec, codec)
    raw_language = tags.get("language", "")
    language = language_prefs.normalize(raw_language) or raw_language.lower()[:16]
    title = tags.get("title", "")[:200]
    default, forced = bool(flags.get("default")), bool(flags.get("forced"))
    number = stream.get("index")
    inside = number if isinstance(number, int) and number >= 0 else index
    if kind == "Subtitle":
        info = _subtitle_info(index, codec, "" if language == "und" else language, title, default=default, forced=forced,
                              impaired=bool(flags.get("hearing_impaired")), external=False)
    else:
        handler = tags.get("handler_name", "")
        if kind == "Audio" and not title and handler.replace(" ", "").casefold() not in MADE_UP_TITLES:
            title = handler[:200]
        info = _common(index, kind, codec, language, title, default, forced)
        if kind == "Audio":
            _audio_info(info, stream, language, title)
        else:
            own = int(_number(stream.get("bit_rate")) or _number(tags.get("bps")) or spare)
            _video_info(info, stream, own)
            if flags.get("attached_pic"):
                kind = info["Type"] = "EmbeddedImage"
    profile, level = stream.get("profile"), stream.get("level")
    if profile and profile != "unknown":
        info["Profile"] = str(profile)
    if kind == "Video" and isinstance(level, int) and level > 0:
        info["Level"] = level
    tag = str(stream.get("codec_tag_string") or "")
    if tag and not tag.startswith("["):
        info["CodecTag"] = tag
    if stream.get("time_base"):
        info["TimeBase"] = str(stream["time_base"])
    return Track(index, kind, codec, info, inside=inside)


def _sidecar(index: int, film: Path, path: Path) -> list[Track]:
    """The tracks of one file beside the film; a VobSub index can hold one for each language."""
    codec = SIDECAR_CODECS[path.suffix.lower()]
    stem = film.stem.casefold()
    tags = set(subtitle_search._tags(path, stem, True))
    language = language_prefs.normalize(subtitle_search.language_of(path, stem, loose=True))
    impaired = bool(tags & {"sdh", "cc"}) or ("hi" in tags and language != "hin")
    spoken, on = _vobsub_languages(path) if path.suffix.lower() == ".idx" else ([""], -1)
    tracks = []
    for n, said in enumerate(spoken):
        info = _subtitle_info(index + n, codec, language_prefs.normalize(said) or language, "", default="default" in tags or n == on,
                              forced=bool(tags & {"forced", "foreign"}), impaired=impaired, external=True)
        tracks.append(Track(index + n, "Subtitle", codec, {**info, "TimeBase": "1/1000", "Path": path.name}, inside=n, beside=path))
    return tracks


def _fonts(streams: list[dict], beside: int) -> list[dict[str, Any]]:
    """Fonts stored in the film, for apps that draw styled subtitles themselves."""
    found = []
    for stream in streams:
        said = stream.get("tags")
        tags: dict = said if isinstance(said, dict) else {}
        name, kind = str(tags.get("filename") or "")[:200], str(tags.get("mimetype") or "")[:100]
        suffix = font_attachments._suffix_for(name, kind) if stream.get("codec_type") == "attachment" else None
        if suffix and isinstance(stream.get("index"), int):
            found.append({"Codec": str(stream.get("codec_name") or suffix[1:]), "Index": beside + stream["index"],
                          "FileName": name, "MimeType": kind or "font/" + suffix[1:]})
    return found[:font_attachments.MAX_FONTS]


def media(service: Any, item: Item, *, deep: bool = True) -> Media:
    """Everything known about the item's one file. ``deep`` may run a probe; without it nothing is started."""
    path = service.library.path(item)
    facts = (_PROBES.get(path, run=deep) if path else None) or service.library.facts(item) or {}
    streams = [s for s in facts.get("streams") or () if isinstance(s, dict)]
    tracks: list[Track] = []
    if path and any(s.get("codec_type") == "video" for s in streams):
        for found in sidecars(path):
            tracks += _sidecar(len(tracks), path, found)
    beside = len(tracks)
    total = int(_number(facts.get("bit_rate")))
    others = sum(int(_number(s.get("bit_rate"))) for s in streams if s.get("codec_type") == "audio")
    for order, stream in enumerate(streams):
        number = stream.get("index")
        track = _track(beside + (number if isinstance(number, int) else order), stream, max(0, total - others))
        if track:
            tracks.append(track)
    duration = _number(facts.get("duration"))
    size = int(_number(facts.get("size")))
    if path and not size:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
    if not total and duration and size:
        total = int(size * 8 / duration)
    source: dict[str, Any] = {
        "Protocol": "File", "Id": item.id, "Type": "Default", "Name": path.stem if path else item.name,
        "Path": path.name if path else item.name,          # never the folder: apps only show it
        "Container": _container(str(facts.get("format_name") or ""), path), "Size": size, "IsRemote": False,
        "ETag": hashlib.sha256(f"{item.key}\0{size}".encode("utf-8", "surrogatepass")).hexdigest()[:32],
        "RunTimeTicks": round(duration * TICKS), "ReadAtNativeFramerate": False, "IgnoreDts": False,
        "IgnoreIndex": False, "GenPtsInput": False, "SupportsTranscoding": True, "SupportsDirectStream": True,
        "SupportsDirectPlay": True, "IsInfiniteStream": False, "UseMostCompatibleTranscodingProfile": False,
        "RequiresOpening": False, "RequiresClosing": False, "RequiresLooping": False, "SupportsProbing": True,
        "MediaStreams": [t.info for t in tracks], "MediaAttachments": _fonts(streams, beside), "Formats": [], "Bitrate": total,
        "RequiredHttpHeaders": {}, "TranscodingSubProtocol": "http", "HasSegments": False}
    if any(t.kind == "Video" for t in tracks):
        source["VideoType"] = "VideoFile"
    sound = [t for t in tracks if t.kind == "Audio"]
    if sound:
        source["DefaultAudioStreamIndex"] = next((t for t in sound if t.info["IsDefault"]), sound[0]).index
    return Media(path, source, tuple(tracks), duration, facts)


def media_source(service: Any, item: Item, *, deep: bool = False) -> dict[str, Any]:
    """MediaSourceInfo for a list or a details page. Lists must leave ``deep`` off: it probes the file."""
    return media(service, item, deep=deep).source
