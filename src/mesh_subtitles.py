"""Subtitle files beside a film that another SmoothCast computer shares (#10756).

``GET /mesh/subtitles/<content key>`` lists the text subtitles that lie beside that film, and
``.../<id>`` sends one as it is. Only the mesh's own computers get an answer, and only for a film
in a shared folder. Nothing says what a file is called or where it lies.

The computer that casts fetches them once for each film, in the background. It checks the text and
writes it anew as UTF-8 before anything reads it. An older SmoothCast does not know the address:
then there are none, and nobody is told or asked again.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
import hashlib
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import egress
from mesh_file_wire import KEY, identity_body, parse_wire_uint, read_body
import task_runtime

PREFIX = "/mesh/subtitles/"
SUFFIXES = frozenset({".srt", ".vtt", ".ass", ".ssa"})
MAX_FILES = 16
MAX_BYTES = 16 * 1024 * 1024        # one file; the same as subtitle_encoding.MAX_SUBTITLE_BYTES
MAX_ALL_BYTES = 32 * 1024 * 1024    # all files of one film
MAX_LIST_BYTES = 64 * 1024
MAX_COMPUTERS = 4
SECONDS = 60.0                      # for everything about one film
ANSWER_SECONDS, FILE_SECONDS = 5.0, 20.0
TRIES = 3                           # a busy computer is asked again, this often in all
_ID = re.compile(r"[0-9a-f]{16}")
_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n|\Z)")
_VTT_HEAD = re.compile(r"WEBVTT(?:[ \t].*)?")
_SRT_TIME = re.compile(r"[ \t]*-?[0-9]+:[0-9]+:[0-9]+[,.][0-9]+ --> ")
_ASS_HEAD = re.compile(r"\[[ \t]*script[ \t]+info[ \t]*\]", re.IGNORECASE)
_ATTACHED = re.compile(r"[ \t]*\[[ \t]*(?:fonts|graphics)[ \t]*\]", re.IGNORECASE)
_SECTION = re.compile(r"[ \t]*\[([^\]\r\n]{1,60})\]")
_SECTIONS = frozenset({"SCRIPT INFO", "V4 STYLES", "V4+ STYLES", "V4++ STYLES", "EVENTS"})
_LANGUAGE = re.compile(r"[a-z]{2,3}")


# -- the computer that has the film ---------------------------------------------------
class SharedSubtitles:
    def __init__(self, resolve: Callable[[str], Path | None], known: Callable[[str], bool]) -> None:
        import library_replication
        self._resolve, self._known = resolve, known
        self._limit = library_replication.RateLimiter()
        self._slots = threading.BoundedSemaphore(2)
        self._secret = secrets.token_bytes(16)      # an id must not let anyone test a guess at a file's name

    def answer(self, path: str, address: str) -> tuple[int, dict | bytes]:
        """Status and body. Whoever may not ask, and whatever is not there, get the same 404."""
        key, _, wanted = path.removeprefix(PREFIX).partition("/")
        if not self._known(address) or not KEY.fullmatch(key) or (wanted and not _ID.fullmatch(wanted)):
            return 404, b""
        if self._limit.allow(address) or not self._slots.acquire(blocking=False):
            return 429, b""
        try:
            film = self._resolve(key)
            files = {} if film is None else self._files(film)
            if film is None or (wanted and wanted not in files):
                return 404, b""
            if not wanted:
                return 200, {"files": [{"id": name, **facts} for name, (_path, facts) in files.items()]}
            import subtitle_encoding
            raw = subtitle_encoding._read_regular(files[wanted][0], MAX_BYTES + 1)
            return (200, raw) if 0 < len(raw) <= MAX_BYTES else (404, b"")
        except (OSError, ValueError):               # gone or replaced meanwhile
            return 404, b""
        finally:
            self._slots.release()

    def _files(self, film: Path) -> dict[str, tuple[Path, dict[str, Any]]]:
        import tv_apps_media
        found: dict[str, tuple[Path, dict[str, Any]]] = {}
        for path in tv_apps_media.sidecars(film):
            suffix = path.suffix.lower()
            if suffix not in SUFFIXES:
                continue
            size = path.lstat().st_size
            if not 0 < size <= MAX_BYTES:
                continue
            info = tv_apps_media._sidecar(0, film, path)[0].info
            name = hashlib.blake2b(str(path).encode("utf-8", "surrogatepass"), digest_size=8, key=self._secret).hexdigest()
            found[name] = path, {"type": suffix[1:], "size": size, "language": str(info.get("Language") or ""),
                                 "forced": bool(info.get("IsForced")), "impaired": bool(info.get("IsHearingImpaired"))}
            if len(found) == MAX_FILES:
                break
        return found


# -- the computer that casts it ---------------------------------------------------------
@dataclass(frozen=True)
class PeerFile:
    path: Path
    label: str
    forced: bool


class _Busy(OSError):
    """The other computer asked for a pause."""


def checked(raw: bytes, suffix: str, language: str) -> bytes:
    """The file as UTF-8, by the same rules as one of this computer. ValueError when it is no subtitle."""
    import subtitle_encoding
    if suffix == ".srt":
        text = subtitle_encoding.decode_srt(raw, language)[0].decode("utf-8")
    else:
        text = subtitle_encoding.decode_text(raw, language)[0]
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        raise ValueError("not text")
    text = _begun(text.lstrip("\ufeff \t\r\n"), suffix)
    if suffix in (".ass", ".ssa"):
        text = _without_attachments(text)
    if ("Dialogue:" if suffix in (".ass", ".ssa") else "-->") not in text:
        raise ValueError("no subtitles in it")
    made = text.encode("utf-8")
    if len(made) > MAX_BYTES:
        raise ValueError("too large as UTF-8")
    return made


def _lines(text: str) -> Iterator[str]:
    """One after the other: a large file is mostly lines."""
    return (found[0].strip(" \t\r\n") for found in _LINE.finditer(text))


def _begun(text: str, suffix: str) -> str:
    """*text* with a beginning by which FFmpeg, which goes by the content, knows this kind of file. ValueError
    when it begins like something else."""
    lines = _lines(text)
    if suffix == ".vtt":
        if _VTT_HEAD.fullmatch(next(lines)):
            return text
    elif suffix == ".srt":
        first = next(lines)
        if _SRT_TIME.match(first):
            return "1\n" + text                 # without numbers: FFmpeg looks for one
        if first.isascii() and first.isdigit() and _SRT_TIME.match(next(lines)):
            return text
    elif text.startswith("[Script Info]"):
        return text
    elif _ASS_HEAD.fullmatch(next((line for line in lines if line and not line.startswith((";", "!:"))), "")):
        return "[Script Info]\n" + text         # written otherwise, or after a comment: the same section, named twice
    raise ValueError("it begins like something else")


def _without_attachments(text: str) -> str:
    """Styled subtitles without the fonts and pictures packed into them; every other line stays as it is."""
    kept, start, inside = [], 0, False
    for line in _LINE.finditer(text):
        if _ATTACHED.match(line[0]):
            if not inside:
                kept.append(text[start:line.start()])
            inside = True
        elif inside and (section := _SECTION.match(line[0])):
            name = " ".join(section[1].split())
            # A packed font has lines that begin with "[" too, but no small letters.
            if name.upper() in _SECTIONS or any("a" <= ch <= "z" for ch in name):
                start, inside = line.start(), False
    return "".join(kept) + ("" if inside else text[start:])


class PeerSubtitles:
    """What lies beside one film on another computer. Looked for once, by a thread of its own."""

    def __init__(self, media: str, key: str, computers: Callable[[], Iterable[str]]) -> None:
        self.media, self._key, self._computers = media, key, computers
        self.files: list[PeerFile] = []     # only what is here, checked and ready; replaced as a whole
        self.looking = True                 # nobody knows yet whether there are any
        self.missing = False                # there are some, or there may be, that did not arrive
        self._folder = tempfile.TemporaryDirectory(prefix="sc-peer-subs-", ignore_cleanup_errors=True)
        self._scope = task_runtime.shared().scope(deadline=SECONDS)
        if task_runtime.shared().spawn_daemon("peer-subtitles", self._scope, lambda _scope: self._look()) is None:
            self.looking = False

    def close(self) -> None:
        """Another film, or the end: stop, and keep nothing."""
        self._scope.cancel()
        self.files = []
        self._folder.cleanup()

    def _look(self) -> None:
        try:
            for url in list(self._computers())[:MAX_COMPUTERS]:
                if self._scope.cancelled or self._fetch(url):
                    break
        finally:
            self.looking = False
            if self._scope.revoked:
                self._folder.cleanup()          # a file may have been on its way while it was closed

    def _fetch(self, url: str) -> bool:
        """Whether this computer had any. Nothing that goes wrong here is more than missing subtitles."""
        try:
            rows = self._rows(self._get(url, "", MAX_LIST_BYTES, ANSWER_SECONDS))
        except (OSError, HTTPException, ValueError, RecursionError):
            self.missing = True
            return False
        self.missing, total = False, 0
        for number, (name, suffix, language, size, facts) in enumerate(rows):
            total += size
            try:
                if total > MAX_ALL_BYTES or self._scope.cancelled:
                    raise OSError("too much, or too late")
                raw = self._get(url, "/" + name, size, FILE_SECONDS)
                if raw is None:
                    raise OSError("gone")
                text = checked(raw, suffix, language)
                if self._scope.revoked:
                    return True
                path = Path(self._folder.name) / f"{number}{suffix}"    # never a name from the other computer
                path.write_bytes(text)
            except (OSError, HTTPException, ValueError):
                self.missing = True
                continue
            self.files = [*self.files, PeerFile(path, self._label(language, facts["impaired"]), facts["forced"])]
        return bool(rows)

    def _label(self, language: str, impaired: bool) -> str:
        import tv_apps_media
        label = f"File: {tv_apps_media.language_name(language) if language else 'no language'}{', SDH' if impaired else ''}"
        same = sum(file.label.split(" (")[0] == label for file in self.files)
        return f"{label} ({same + 1})" if same else label

    @staticmethod
    def _rows(body: bytes | None) -> list[tuple[str, str, str, int, dict[str, bool]]]:
        """The list, taken apart; anything in it that is not as agreed makes all of it invalid."""
        if body is None:
            return []                       # no such film, or a SmoothCast that does not know this
        import language_prefs
        data = json.loads(body)
        rows = data.get("files") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) > MAX_FILES:
            raise ValueError("not a list of subtitles")
        found = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("not a subtitle")
            name, kind, size, language = (row.get(field) for field in ("id", "type", "size", "language"))
            if (not isinstance(name, str) or not _ID.fullmatch(name) or not isinstance(kind, str) or f".{kind}" not in SUFFIXES
                    or type(size) is not int or not 0 < size <= MAX_BYTES):
                raise ValueError("not a subtitle")
            code = language_prefs.normalize(language)
            found.append((name, f".{kind}", code if _LANGUAGE.fullmatch(code) else "", size,
                          {"forced": row.get("forced") is True, "impaired": row.get("impaired") is True}))
        return found

    def _get(self, url: str, rest: str, limit: int, seconds: float) -> bytes | None:
        """The body, or None for a 404. OSError when it does not arrive whole and in time."""
        for turn in range(TRIES):
            try:
                return self._ask(url, rest, limit, seconds)
            except _Busy:
                if turn == TRIES - 1 or self._scope.wait(1.0):
                    raise
        return None

    def _ask(self, url: str, rest: str, limit: int, seconds: float) -> bytes | None:
        egress.check_url(url, schemes=("http",), allow_lan=True, allow_loopback=True, allow_public=False)
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port or 80
        conn = HTTPConnection(host, port, timeout=ANSWER_SECONDS)
        try:
            conn.request("GET", f"{PREFIX}{self._key}{rest}", headers={"Host": f"[{host}]:{port}" if ":" in host else f"{host}:{port}"})
            reply = conn.getresponse()
            if reply.status in (429, 503):
                raise _Busy("busy")
            if reply.status == 404:
                return None
            length = parse_wire_uint(reply.getheader("Content-Length"))
            if reply.status != 200 or not identity_body(reply) or length is None or not 0 < length <= limit:
                raise OSError("not what was asked for")
            body = read_body(reply, length, time.monotonic(), seconds, None)
            if len(body) != length:
                raise OSError("cut short")
            return body
        finally:
            conn.close()
