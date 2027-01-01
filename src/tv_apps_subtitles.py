"""Subtitles for the apps: any text track of a film in the format an app asks for, Blu-ray pictures as
they are, and the fonts stored in a film.

What is inside a film is taken out once and kept: all texts together, because the whole file must be
read for one, but pictures, which are big, only for the track asked for. Text is UTF-8 from here on, whatever a file beside the film was written in.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import cache_policy
import font_attachments
import media_tools
import paths
import process_identity
import process_priority
import store
import subtitle_encoding
import tv_apps_decide as decide
import tv_apps_http as web
import tv_apps_media
from tv_apps_library import clean_id
from tv_apps_media import TICKS, Media, Track

PICTURES = "pgssub"                             # the one kind of picture that is a file of its own
EXTRACT_SECONDS = 900.0                         # a very long film on a slow disk; the app is told to retry sooner
WAIT_SECONDS = 100.0
MUXERS = {"ass": "ass", "subrip": "srt", PICTURES: "sup"}
MAX_PICTURES = 200 * 1024 * 1024                # a very long disc has about a third of this
KEPT_FILMS, KEPT_BYTES = 200, 256 * 1024 * 1024
MAX_CUES = 100_000
TS_TICKS = 900_000                              # where this server's transport streams start: ten seconds, at 90 kHz
KINDS = {"subrip": "application/x-subrip", "webvtt": "text/vtt", "ass": "text/x-ssa", "ssa": "text/x-ssa",
         "js": "application/json", "json": "application/json"}
_TIMES = re.compile(r"\s*((?:\d+:)?\d{1,2}:\d{1,2}[.,]\d{1,3})\s*-->\s*((?:\d+:)?\d{1,2}:\d{1,2}[.,]\d{1,3})(.*)")
_ASS_TAGS = re.compile(r"\{[^}]*\}")
_DRAWING = re.compile(r"\{[^}]*\\p[1-9]")
_OTHER_TAGS = re.compile(r"</?(?!/?[ibu]>)[a-zA-Z][^<>]*>")
ASS_HEAD = """[Script Info]
ScriptType: v4.00+
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, \
StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,18,&H00FFFFFF,&H0000FFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,1,2,10,10,12,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str
    place: str = ""                             # WebVTT's own words about where it is drawn
    number: int = 0                             # among all cues of the film, also when only some are sent


# -- reading ---------------------------------------------------------------
def _seconds(clock: str) -> float:
    total = 0.0
    for part in clock.strip().replace(",", ".").split(":"):
        total = total * 60 + float(part)
    return total


def cues(text: str, kind: str) -> list[Cue]:
    """Every cue in order of time; what cannot be read is left out."""
    found = _ass_cues(text) if kind in ("ass", "ssa") else _plain_cues(text, kind == "webvtt")
    rows = sorted((c for c in found if c.end > c.start and c.text), key=lambda c: (c.start, c.end))
    return [replace(c, number=n) for n, c in enumerate(rows, 1)]


def _plain_cues(text: str, vtt: bool) -> list[Cue]:
    found: list[Cue] = []
    lines: list[str] = []                       # of the open cue, then of whatever follows it

    def close(more: bool) -> None:
        if more and lines and (lines[-1].strip().isdecimal() or (vtt and len(lines) > 1 and not lines[-2].strip())):
            lines.pop()                         # the number or name of the next cue
        if found:
            found[-1] = replace(found[-1], text="\n".join(lines).strip("\n "))
        lines.clear()

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        times = _TIMES.match(line)
        if times:
            close(True)
            if len(found) >= MAX_CUES:
                return found
            found.append(Cue(_seconds(times[1]), _seconds(times[2]), "", times[3].strip() if vtt else ""))
        else:
            lines.append(line.rstrip())
    close(False)
    return [replace(c, text=c.text.split("\n\n")[0]) for c in found] if vtt else found     # what follows a gap is a note


def _ass_cues(text: str) -> list[Cue]:
    names = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    found: list[Cue] = []
    events = False
    for line in text.splitlines():
        if line.startswith("["):
            events = line.strip().lower() == "[events]"
        elif events and line.startswith("Format:"):
            names = [name.strip().lower() for name in line[7:].split(",")]
        elif events and line.startswith("Dialogue:") and len(found) < MAX_CUES:
            row = dict(zip(names, line[9:].split(",", len(names) - 1)))
            words = row.get("text", "")
            if _DRAWING.search(words):
                continue                        # a picture made of lines, not something to read
            try:
                start, end = _seconds(row["start"]), _seconds(row["end"])
            except (KeyError, ValueError):
                continue
            words = _ASS_TAGS.sub("", words).replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
            found.append(Cue(start, end, words.strip()))
    return found


# -- writing -----------------------------------------------------------------
def _clock(seconds: float, mark: str = ".") -> str:
    ms = max(0, round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{mark}{ms % 1000:03d}"


def _ass_clock(seconds: float) -> str:
    cs = max(0, round(seconds * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _simple(text: str) -> str:
    """Only the marks every app draws: italic, bold and underlined. No blank line: in WebVTT it ends the cue."""
    plain = _OTHER_TAGS.sub("", _ASS_TAGS.sub("", text)).replace("-->", "->")
    return "\n".join(line for line in plain.split("\n") if line.strip())


def write(rows: list[Cue], kind: str, *, ts_ticks: int | None = None) -> str:
    if kind == "webvtt":
        head = "WEBVTT\n" + (f"X-TIMESTAMP-MAP=MPEGTS:{ts_ticks},LOCAL:00:00:00.000\n" if ts_ticks is not None else "")
        return head + "".join(f"\n{_clock(c.start)} --> {_clock(c.end)}{' ' * bool(c.place)}{c.place}\n{_simple(c.text)}\n" for c in rows)
    if kind in ("js", "json"):
        return json.dumps({"TrackEvents": [
            {"Id": str(c.number), "Text": _simple(c.text), "StartPositionTicks": round(c.start * TICKS), "EndPositionTicks": round(c.end * TICKS)}
            for c in rows]}, ensure_ascii=False)
    if kind in ("ass", "ssa"):
        def styled(text: str) -> str:
            plain = re.sub(r"<(/?)([ibu])>", lambda m: f"{{\\{m[2]}{0 if m[1] else 1}}}", _simple(text))
            return plain.replace("\n", "\\N")
        return ASS_HEAD + "".join(f"Dialogue: 0,{_ass_clock(c.start)},{_ass_clock(c.end)},Default,,0,0,0,,{styled(c.text)}\n" for c in rows)
    return "".join(f"{n}\n{_clock(c.start, ',')} --> {_clock(c.end, ',')}\n{c.text}\n\n" for n, c in enumerate(rows, 1))


def between(rows: list[Cue], start: float, end: float, *, keep_times: bool) -> list[Cue]:
    """The cues seen from *start* on; counted from there unless the app wants the film's own times."""
    away = 0.0 if keep_times else start
    return [replace(c, start=max(0.0, c.start - away), end=c.end - away) for c in rows if c.end > start and c.start < end]


def convert(text: str, have: str, want: str, start: float = 0.0, end: float = math.inf, *, keep_times: bool = False,
            ts_ticks: int | None = None) -> str:
    # Like the reference server: a file already in the asked format goes out whole, with its own times.
    if have == want != "webvtt" or (have in ("ass", "ssa") and want in ("ass", "ssa")):
        return text
    if have == want and start <= 0 and end == math.inf and ts_ticks is None:
        return text
    return write(between(cues(text, have), start, end, keep_times=keep_times), want, ts_ticks=ts_ticks)


# -- getting the text -----------------------------------------------------------
class Texts:
    """The text of a track, from the file beside the film or taken out of the film once."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._change = threading.Condition()
        self._busy: dict[str, subprocess.Popen | None] = {}
        self._closed = False

    def text(self, media: Media, track: Track) -> tuple[str, str]:
        """(UTF-8 text, codec it is written in). Raises HttpError when there is none."""
        if not track.text:
            raise web.HttpError(400, "This subtitle is a picture, not text")
        try:
            if track.beside is not None:
                raw = subtitle_encoding._read_regular(track.beside, subtitle_encoding.MAX_SUBTITLE_BYTES)
                hint = str(track.info.get("Language") or "") or subtitle_encoding.name_language(track.beside)
                return subtitle_encoding.decode_text(raw, hint)[0], decide.codec(track.codec)
            kind = _inside_kind(track)
            texts = [t for t in media.tracks if t.kind == "Subtitle" and t.text and t.beside is None]
            folder = self._taken_out(media, "", lambda key, part: self._extract(media, texts, key, part))
            raw = subtitle_encoding._read_regular(folder / _name(track), subtitle_encoding.MAX_SUBTITLE_BYTES)
            return subtitle_encoding.decode_text(raw)[0], kind
        except (OSError, ValueError):           # gone, empty, or not text
            raise web.HttpError(404, "This subtitle cannot be read") from None

    def pictures(self, media: Media, track: Track) -> Path:
        """The file of a Blu-ray track, for apps that draw it themselves."""
        if track.beside is not None:
            return track.beside
        try:
            return self._taken_out(media, f"-{track.inside}", lambda key, part: self._extract(media, [track], key, part)) / _name(track)
        except OSError:
            raise web.HttpError(404, "This subtitle cannot be read") from None

    def font(self, media: Media, number: int) -> Path:
        """A font stored in the film, by FFmpeg's stream number. Never the name written in the film."""
        def make(_key: str, part: Path) -> None:
            if media.path is None or font_attachments.prepare_fonts(media.path, part, "kept") is None:
                raise OSError("no fonts")
        try:
            found = list((self._taken_out(media, "-fonts", make) / "fonts-kept").glob(f"font-{number}.*"))
        except OSError:
            found = []
        if not found:
            raise web.HttpError(404, "The film has no such font")
        return found[0]

    def _taken_out(self, media: Media, part_of: str, make: Callable[[str, Path], None]) -> Path:
        """The folder *make* once filled from this film; *part_of* tells apart what is taken out separately."""
        assert media.path is not None
        seen = media.path.stat()
        name = f"{media.path}\0{seen.st_size}\0{seen.st_mtime_ns}".encode("utf-8", "surrogatepass")
        key = hashlib.sha256(name).hexdigest()[:32] + part_of
        root = paths.ensure_private(self._root or paths.cache_dir() / "tv-apps-text")
        folder = root / key
        with self._change:
            if key in self._busy:               # somebody else is at it; it goes on even if this app gives up
                if not self._change.wait_for(lambda: key not in self._busy, WAIT_SECONDS):
                    raise web.HttpError(503, "The subtitles are still being taken out of the film")
            if folder.is_dir():
                folder.touch()                  # the newest are kept longest
                return folder
            if self._closed:
                raise web.HttpError(503)
            self._busy[key] = None
        part = root / f"part-{secrets.token_hex(8)}"
        try:
            part.mkdir(mode=0o700)
            make(key, part)
            part.rename(folder)
        finally:
            shutil.rmtree(part, ignore_errors=True)
            with self._change:
                self._busy.pop(key, None)
                self._change.notify_all()
        _tidy(root)
        return folder

    def _extract(self, media: Media, tracks: list[Track], key: str, part: Path) -> None:
        args = [media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist",
                "file", "-copyts", "-start_at_zero", "-i", "file:" + str(media.path)]
        for track in tracks:
            kind = _inside_kind(track)
            same = decide.codec(track.codec) in (kind, "ssa")
            most = subtitle_encoding.MAX_SUBTITLE_BYTES if track.text else MAX_PICTURES
            args += ["-map", f"0:{track.inside}", "-c:s", "copy" if same else "srt", "-fs", str(most), "-f", MUXERS[kind], _name(track)]
        # FFmpeg counts a broadcast's or Blu-ray's zero from the streams it is asked for, so picture and sound take part.
        args += ["-map", "0:v:0?", "-map", "0:a?", "-c", "copy", "-f", "null", "-"]
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=part,
                                env=process_identity.tagged_environment("encoder"), **process_priority.launch_kwargs())
        process_priority.lower(proc)
        with self._change:
            self._busy[key] = proc
            if self._closed:
                proc.kill()
        try:
            if proc.wait(EXTRACT_SECONDS) and not any(part.iterdir()):
                raise OSError("no subtitles taken out")
            if self._closed:
                raise OSError("closing")
        except subprocess.TimeoutExpired:
            raise OSError("took too long") from None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(5)

    def stage(self, media: Media, track: Track, folder: Path) -> str:
        """Write what FFmpeg must draw into *folder*; returns the filter's words, relative to it."""
        text, kind = self.text(media, track)
        if kind in ("ass", "ssa"):
            store.replace_bytes(folder / "drawn.ass", text.encode("utf-8", "replace"), durable=False)
            fonts = font_attachments.prepare_fonts(media.path, folder, "fonts") if media.path and track.beside is None else None
            return "drawn.ass" + (f":fontsdir={fonts.name}" if fonts else "")
        store.replace_bytes(folder / "drawn.srt", convert(text, kind, "subrip").encode("utf-8", "replace"), durable=False)
        return "drawn.srt"

    def close(self) -> None:
        with self._change:
            self._closed = True
            for proc in self._busy.values():
                if proc is not None:
                    proc.kill()
            self._change.wait_for(lambda: not self._busy, 3.0)


def _inside_kind(track: Track) -> str:
    kind = decide.codec(track.codec)
    return kind if kind == PICTURES else "ass" if kind in ("ass", "ssa") else "subrip"


def _name(track: Track) -> str:
    return f"{track.inside}.{MUXERS[_inside_kind(track)]}"


def _tidy(root: Path) -> None:
    """Forget the films used longest ago, and what a crash left half done."""
    kept = total = 0
    aged = []
    for folder in root.iterdir():
        try:
            aged.append((folder.stat().st_mtime, folder))
        except OSError:
            continue
    for when, folder in sorted(aged, reverse=True):
        if folder.name.startswith("part-"):
            if time.time() - when > 2 * EXTRACT_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)
            continue
        kept, total = kept + 1, total + cache_policy.directory_size(folder)
        if kept > KEPT_FILMS or total > KEPT_BYTES:
            shutil.rmtree(folder, ignore_errors=True)


# -- addresses ---------------------------------------------------------------------
def register(router: web.Router) -> None:
    here = "/Videos/{id}/{source}/Subtitles/{index}"
    # Players fetch these without a header: see Playback.allowed.
    router.add("GET", here + "/Stream.{format}", stream, auth=False)
    router.add("GET", here + "/{start}/Stream.{format}", stream, auth=False)
    router.add("GET", here + "/subtitles.m3u8", playlist)
    router.add("GET", "/Videos/{id}/{source}/Attachments/{index}", font, auth=False)


def address(item_id: str, dashed: str, index: int, kind: str, token: str) -> str:
    return f"/Videos/{dashed}/{item_id}/Subtitles/{index}/0/Stream.{kind}?{urllib.parse.urlencode({'ApiKey': token})}"


def font_address(item_id: str, dashed: str, index: int, token: str) -> str:
    return f"/Videos/{dashed}/{item_id}/Attachments/{index}?{urllib.parse.urlencode({'ApiKey': token})}"


def _film(service: Any, request: web.Request) -> Media:
    item = service.library.item(request.args["id"])
    if item is None or service.library.path(item) is None or clean_id(request.args["source"]) != item.id:
        raise web.HttpError(404, "This is no longer in the library")
    return tv_apps_media.media(service, item)


def font(service: Any, request: web.Request) -> web.Response:
    if not service.playback.allowed(request, clean_id(request.args["id"])):
        raise web.HttpError(401)
    media = _film(service, request)
    known = next((f for f in media.source["MediaAttachments"] if str(f["Index"]) == request.args["index"]), None)
    if known is None:
        raise web.HttpError(404, "The film has no such font")
    path = service.playback.texts.font(media, known["Index"] - sum(1 for t in media.tracks if t.beside))
    # The kind by what the file is, not by what the film says it is: that could be a web page.
    return web.Response(content_type="font/" + path.suffix[1:], file=path)


def _track(service: Any, request: web.Request) -> tuple[Media, Track]:
    media = _film(service, request)
    index = request.args["index"]
    track = media.track(int(index), "Subtitle") if index.isdecimal() and len(index) < 6 else None
    if track is None:
        raise web.HttpError(404, "The film has no such subtitle")
    return media, track


def _ticks(value: object, default: float) -> float:
    text = str(value or "")
    return int(text) / TICKS if text.isdecimal() and len(text) < 19 else default


def stream(service: Any, request: web.Request) -> web.Response:
    if not service.playback.allowed(request, clean_id(request.args["id"])):
        raise web.HttpError(401)
    kind = decide.codec(request.args["format"])
    if kind not in KINDS and kind != PICTURES:
        raise web.HttpError(400, "No such subtitle format")
    media, track = _track(service, request)
    if kind == PICTURES:
        if decide.codec(track.codec) != kind:
            raise web.HttpError(400, "This subtitle is of another kind")
        return web.Response(content_type="application/octet-stream", file=service.playback.texts.pictures(media, track))
    text, have = service.playback.texts.text(media, track)
    start = _ticks(request.args.get("start") or request.q("startpositionticks"), 0.0)
    ts_ticks = None
    if request.q_bool("addvtttimemap"):
        ts_ticks = 0 if request.q("segments") == "mp4" else TS_TICKS
    body = convert(text, have, kind, start, _ticks(request.q("endpositionticks"), math.inf),
                   keep_times=bool(request.q_bool("copytimestamps")), ts_ticks=ts_ticks)
    return web.Response(content_type=KINDS[kind], body=body.encode("utf-8", "replace"))


def manifest(media: Media, item_id: str, chosen: int, container: str, token: str) -> list[str]:
    """The master playlist's lines about the text tracks."""
    lines = []
    for track in media.tracks:
        if track.kind != "Subtitle" or not track.text:
            continue
        name = re.sub(r'["\r\n]', "'", str(track.info.get("DisplayTitle") or track.codec))
        words = urllib.parse.urlencode({"SegmentLength": 30, "Segments": container, "ApiKey": token})
        language = re.sub(r"[^A-Za-z0-9-]", "", str(track.info.get("Language") or ""))
        lines.append(f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="{name}",DEFAULT={"YES" if track.index == chosen else "NO"},'
                     f'FORCED={"YES" if track.info.get("IsForced") else "NO"},AUTOSELECT=YES,'
                     f'URI="{item_id}/Subtitles/{track.index}/subtitles.m3u8?{words}"' + (f',LANGUAGE="{language}"' if language else ""))
    return lines


def playlist(service: Any, request: web.Request) -> web.Response:
    media, _track_ = _track(service, request)
    length = max(5, min(600, request.q_int("segmentlength") or 30))
    lines = ["#EXTM3U", f"#EXT-X-TARGETDURATION:{length}", "#EXT-X-VERSION:3", "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    token = request.app()["token"]
    for start in range(0, min(math.ceil(media.duration), 200_000 * length), length):
        words = urllib.parse.urlencode({"CopyTimestamps": "true", "AddVttTimeMap": "true", "Segments": request.q("segments"),
                                        "StartPositionTicks": start * TICKS, "EndPositionTicks": (start + length) * TICKS, "ApiKey": token})
        lines += [f"#EXTINF:{min(length, media.duration - start):.6f},", f"stream.vtt?{words}"]
    return web.Response(content_type="application/vnd.apple.mpegurl", body="\n".join([*lines, "#EXT-X-ENDLIST", ""]).encode())
