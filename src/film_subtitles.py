"""The subtitles of one film for the room's own web players: which there are, and their words.

The tracks are found and read by the code the Jellyfin apps use, so a film offers the same ones
everywhere. Taking a track out reads the whole film, which can take minutes from a slow disk: that
runs in the background, once per film, and the page asks again.
"""
from __future__ import annotations

import collections
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import html
import json
from pathlib import Path
import re
import threading
from typing import Any

import error_log
import language_prefs
import paths
import subtitle_charset
import subtitle_encoding
import task_runtime
import tv_apps_media
import tv_apps_subtitles
from tv_apps_library import Item
from tv_apps_media import Track

PROMPT_SECONDS = 1.5        # most answers are ready this soon; after that the page asks again
MAX_KEPT = 16               # answers in memory; the words of a long film are about 200 KB
MAX_WORKING = 2             # films read at the same time
ENCODINGS = tuple(sorted(subtitle_charset.CODECS | {"utf-8", "utf-16"}))
# People choose by the name of the writing, not by a code page.
ENCODING_NAMES = {
    "utf-8": "Unicode (UTF-8)", "utf-16": "Unicode (UTF-16)", "cp1252": "Western European",
    "cp1250": "Central European (Windows)", "iso8859_2": "Central European (ISO)", "cp1251": "Cyrillic (Windows)",
    "koi8_r": "Cyrillic (KOI8)", "cp866": "Cyrillic (DOS)", "iso8859_5": "Cyrillic (ISO)", "cp1253": "Greek",
    "cp1254": "Turkish", "cp1255": "Hebrew", "cp1256": "Arabic", "cp1257": "Baltic", "cp874": "Thai",
    "gb18030": "Chinese, simplified", "big5": "Chinese, traditional", "cp932": "Japanese (Shift-JIS)",
    "euc_jp": "Japanese (EUC)", "cp949": "Korean"}
_KEPT_TAGS = re.compile(r"</?(?!/?[ibu]>)[a-zA-Z][^<>]*>")
_ASS_TAGS = re.compile(r"\{\\[^{}]*\}")
_AT_TOP = re.compile(r"\{[^{}]*\\an?[789](?!\d)")
_TOP_LINE = re.compile(r"\bline:(?:[0-6]|[1-3]?\d(?:\.\d+)?%)(?![\d%])")


class SubtitlesUnavailable(Exception):
    """The film has no such subtitle, or it cannot be read."""


@dataclass(frozen=True)
class _Film:
    """One file, standing in for the apps' library, which only knows files in shared folders."""
    file: Path

    @property
    def library(self) -> _Film:
        return self

    def path(self, _item: Item) -> Path:
        return self.file

    def facts(self, _item: Item) -> None:
        return None


def _media(film: Path) -> tv_apps_media.Media:
    return tv_apps_media.media(_Film(film), Item(id="0" * 32, kind="Movie", name=film.stem))


def track_id(track: Track) -> str:
    """Stays the same when another file is put beside the film."""
    if track.beside is None:
        return f"in{track.inside}"
    return "by" + hashlib.sha256(track.beside.name.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _label(info: dict[str, Any], beside: bool) -> str:
    language, title = str(info.get("Language") or ""), str(info.get("Title") or "")
    words = [tv_apps_media.language_name(language) if language else "", title,
             "Forced" if info.get("IsForced") else "", "Hearing impaired" if info.get("IsHearingImpaired") else "",
             "file beside the film" if beside else ""]
    said: list[str] = []
    for word in words:
        if word and word.casefold() not in " ".join(said).casefold():
            said.append(word)
    label = " · ".join(said) or "Subtitles"
    return label[0].upper() + label[1:]


def describe(tracks: Sequence[Track]) -> list[dict[str, Any]]:
    """What the picker shows, with no file names or folders in it."""
    rows = []
    for track in tracks:
        if track.kind == "Subtitle":
            rows.append({"id": track_id(track), "label": _label(track.info, track.beside is not None),
                         "language": str(track.info.get("Language") or ""), "default": bool(track.info.get("IsDefault")),
                         "forced": bool(track.info.get("IsForced")), "beside": track.beside is not None, "text": track.text})
    seen: collections.Counter[str] = collections.Counter()
    for row in rows:                                    # two English tracks must not look like one
        label = str(row["label"])
        seen[label] += 1
        if seen[label] > 1:
            row["label"] = f"{label} ({seen[label]})"
    return rows


def first_choice(rows: Sequence[dict[str, Any]], mode: str, preferred: Sequence[str]) -> str:
    """The track shown before anyone picks one; "" for none.

    A file somebody put beside the film is wanted. Of the film's own tracks, only those in the
    person's language or marked for showing (default, or forced: the foreign lines) come on.
    """
    if mode == "off":
        return ""
    wanted = [code for code in (language_prefs.normalize(p) for p in preferred) if code]

    def rank(row: dict[str, Any]) -> tuple:
        known = row["language"] in wanted
        return (not known, wanted.index(row["language"]) if known else 0, row["forced"], not row["beside"], not row["default"])

    able = [row for row in rows if row["text"] and (
        (row["beside"] and mode != "embedded") or row["default"] or row["forced"] or row["language"] in wanted)]
    return min(able, key=rank)["id"] if able else ""


def cue_rows(text: str, kind: str) -> list[list]:
    """[start, end, words, 1 when the film puts it at the top]; only <i>, <b> and <u> are left in the words."""
    rows = []
    for cue in tv_apps_subtitles.cues(text, kind):
        top = bool(_AT_TOP.search(cue.text) or _TOP_LINE.search(cue.place))
        words = _ASS_TAGS.sub("", _KEPT_TAGS.sub("", cue.text)).replace("\\N", "\n").replace("\\h", " ")
        if kind == "webvtt":
            words = html.unescape(words)
        words = "\n".join(line.strip() for line in words.split("\n") if line.strip())
        if words:
            rows.append([round(cue.start, 3), round(cue.end, 3), words, int(top)])
    return rows


def webvtt(rows: Sequence[Sequence]) -> str:
    """The same rows for a player that draws subtitles itself."""
    def words(text: str) -> str:
        plain = html.escape(text, quote=False)
        return re.sub(r"&lt;(/?[ibu])&gt;", r"<\1>", plain)

    return "WEBVTT\n" + "".join(
        f"\n{_clock(start)} --> {_clock(end)}{' line:0' if top else ''}\n{words(text)}\n" for start, end, text, top in rows)


def _clock(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def loaded(raw: bytes, kind: str, encoding: str = "") -> list[list]:
    """The rows of a subtitle file somebody loaded into a player. Nothing is kept."""
    try:
        text = raw.decode(encoding, "replace").lstrip("\ufeff") if encoding else subtitle_encoding.decode_text(raw)[0]
    except ValueError:
        raise SubtitlesUnavailable("The writing in this file is not one the room knows. Choose it by hand.") from None
    rows = cue_rows(text, kind)
    if not rows:
        raise SubtitlesUnavailable("There are no subtitles in this file that can be read.")
    return rows


class FilmSubtitles:
    """Answers about films, each worked out once in the background."""

    def __init__(self, root: Path | None = None) -> None:
        self._texts = tv_apps_subtitles.Texts(root or paths.cache_dir() / "film-text")
        self._scope = task_runtime.shared().scope()
        self._change = threading.Condition()
        self._answers: collections.OrderedDict[tuple, dict] = collections.OrderedDict()
        self._working: set[tuple] = set()

    def tracks(self, film: Path) -> list[dict[str, Any]] | None:
        """The rows of ``describe``; None while the film is still being looked at."""
        found = self._answer(("tracks", *_seen(film)), lambda: {"rows": describe(_media(film).tracks)})
        return None if found is None else found["rows"]

    def cues(self, film: Path, track: str, encoding: str = "") -> bytes | None:
        """The track's cues as JSON; None while they are being taken out of the film."""
        found = self._answer(("cues", *_seen(film), track, encoding), lambda: {"json": self._read(film, track, encoding)})
        return None if found is None else found["json"]

    def _read(self, film: Path, wanted: str, encoding: str) -> bytes:
        media = _media(film)
        track = next((t for t in media.tracks if t.kind == "Subtitle" and track_id(t) == wanted), None)
        if track is None or not track.text:
            raise SubtitlesUnavailable("The film has no such subtitle")
        if encoding and track.beside is not None:
            raw = subtitle_encoding._read_regular(track.beside, subtitle_encoding.MAX_SUBTITLE_BYTES)
            text, kind = raw.decode(encoding, "replace").lstrip("\ufeff"), track.codec
        else:
            text, kind = self._texts.text(media, track)
        rows = cue_rows(text, kind)
        if not rows:
            raise SubtitlesUnavailable("This subtitle has no lines that can be shown")
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")

    def _answer(self, key: tuple, work: Callable[[], dict]) -> dict | None:
        with self._change:
            if key not in self._answers and key not in self._working and len(self._working) < MAX_WORKING:
                self._working.add(key)
                if task_runtime.shared().spawn_daemon("film-subtitles", self._scope, lambda _scope: self._work(key, work)) is None:
                    self._working.discard(key)
            self._change.wait_for(lambda: key in self._answers, PROMPT_SECONDS)
            found = self._answers.get(key)
            if found is None:
                return None
            self._answers.move_to_end(key)
            if "problem" in found:
                del self._answers[key]                  # said once; a second try really tries again
                raise SubtitlesUnavailable(found["problem"])
            return found

    def _work(self, key: tuple, work: Callable[[], dict]) -> None:
        try:
            found = work()
        except SubtitlesUnavailable as exc:
            found = {"problem": str(exc)}
        except Exception:  # noqa: BLE001 - one unreadable film must not leave the page waiting for ever
            error_log.log("Subtitles could not be read", exc_info=True, code="subtitle.unreadable")
            found = {"problem": "This subtitle cannot be read"}
        with self._change:
            self._working.discard(key)
            self._answers[key] = found
            while len(self._answers) > MAX_KEPT:
                self._answers.popitem(last=False)
            self._change.notify_all()

    def close(self) -> None:
        self._scope.cancel()
        self._texts.close()


def _seen(film: Path) -> tuple:
    """Changes when the film, or what lies beside it, is replaced."""
    try:
        file = film.stat()
        beside = tuple((path.name, path.stat().st_mtime_ns) for path in tv_apps_media.sidecars(film))
    except OSError:
        raise SubtitlesUnavailable("That film is no longer available") from None
    return str(film), file.st_size, file.st_mtime_ns, beside
