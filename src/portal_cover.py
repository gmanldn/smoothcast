"""Cover art for the web live pane's preview window (#3254). GTK-free.

When a local movie, show or track loads the control owner publishes only an
opaque ``cover_id`` plus a parsed title and year. A background worker then
looks the art up ON THE HOST'S OWN FILES (a poster beside the file, or the
track's embedded picture) and the browser fetches it with ``POST /api/cover``.
Local files never leave the host (external art: ``portal_cover_external``). No
client path or URL is accepted; a miss is a normal answer, never a delay.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
from threading import Lock
import time
from typing import NamedTuple

from media_probe_slots import ProbeBusy
from portal_cover_external import MAX_ART_BYTES as MAX_ART_BYTES, Art as Art, ExternalCover, _sniff

_STEMS = ("poster", "folder", "cover", "front", "movie", "thumb")
_EXTS = (".jpg", ".jpeg", ".png")
_NOISE = re.compile(
    r"\b(?:\d{3,4}p|4k|uhd|hdr\d*|web[- .]?(?:rip|dl)|blu[- .]?ray|bdrip|brrip|dvdrip|hdtv|x26[45]|h[. ]?26[45]|"
    r"hevc|aac\d*|ac3|dts|remux|proper|repack|extended|unrated)\b.*$", re.I)
_EPISODE = re.compile(r"\bS(\d{1,3})E(\d{1,3})\b.*$", re.I)
_YEAR = re.compile(r"[\s.(\[_-]((?:19|20)\d\d)(?=[\s.)\]_-]|$)")


class Cover(NamedTuple):
    path: Path
    title: str
    year: int | None
    audio: bool
    embedded: bool
    query: tuple | None = None  # exact catalogue identity, never a private path


def parse_title(name: str) -> tuple[str, int | None]:
    """Display title and release year from a file name: ``Heat.1995.1080p.mkv`` -> ``("Heat", 1995)``."""
    stem = os.path.splitext(os.path.basename(str(name)))[0]
    year = None
    padded = " " + stem
    # The release year is the last one that is not the title's first word ("2001.A.Space.Odyssey.1968").
    found = [m for m in _YEAR.finditer(padded) if m.start() > 0]
    if found:
        year = int(found[-1].group(1))
        stem = padded[:found[-1].start()].strip() or stem
    stem = _EPISODE.sub(lambda m: f"S{int(m.group(1)):02d} E{int(m.group(2)):02d}", stem)
    stem = _NOISE.sub("", stem)
    text = re.sub(r"[._]+", " ", stem)
    text = re.sub(r"\s+", " ", text).strip(" -")
    return (text or str(name))[:120], year



def _read(path: Path) -> Art | None:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ART_BYTES:
            return None
        with path.open("rb") as handle:
            data = handle.read(MAX_ART_BYTES + 1)
    except OSError:
        return None
    mime = _sniff(data) if len(data) <= MAX_ART_BYTES else None
    return Art(data, mime) if mime else None


def find_sidecar(cover: Cover) -> Art | None:
    """Sidecar precedence is path-specific, so always check it afresh."""
    folder, stem = cover.path.parent, cover.path.stem
    for name in (f"{stem}-poster", stem, *_STEMS):
        for ext in _EXTS:
            art = _read(folder / (name + ext))
            if art is not None:
                return art
    return None


def generate_art(cover: Cover, *, embedded=None) -> Art | None:
    """One bounded local decode; no sidecar lookup or remote acquisition."""
    # For audio, never decode a motion-video frame; honour the cover setting.
    if cover.audio and not cover.embedded:
        return None
    try:
        if cover.audio:
            if embedded is None:
                from screenshot import cover_art
                embedded = cover_art
            data = embedded(cover.path)
        else:
            from screenshot import poster_frame
            data = poster_frame(cover.path)
    except ProbeBusy:
        raise
    except Exception:  # noqa: BLE001 - a miss is normal; never fail the room
        return None
    mime = _sniff(data) if isinstance(data, bytes) and len(data) <= MAX_ART_BYTES else None
    return Art(data, mime) if mime else None


def find_art(cover: Cover, *, embedded=None) -> Art | None:
    """Sidecar, embedded audio art or one bounded non-black video still."""
    return find_sidecar(cover) or generate_art(cover, embedded=embedded)


class CoverBridge:
    """One lazy lookup per published media; HTTP workers see only the opaque token."""

    def __init__(self, start, *, resolve=find_art):
        self._start, self._resolve = start, resolve
        self._lock = Lock()
        self._cover: Cover | ExternalCover | None = None
        self._token: str | None = None
        self._result: tuple[str, Art | None] | None = None
        self._attempts = 0
        self._retry_at = 0.0
        self._admission_rejected = False
        self._reason: str | None = None

    def publish(self, cover: Cover | ExternalCover | None, *, start=None, resolve=None,
                retry_after: float = 0.0) -> str | None:
        with self._lock:
            if cover == self._cover:
                if (cover is None or (retry_after <= 0 and not self._admission_rejected)
                        or self._result is None
                        or self._result[1] is not None or self._attempts >= 3
                        or time.monotonic() < self._retry_at):
                    return self._token
            else:
                self._attempts = 0
                self._reason = None  # a retry for the same media keeps its last reason
            self._attempts += 1
            self._retry_at = time.monotonic() + retry_after
            self._cover = cover
            self._token = secrets.token_hex(16) if cover is not None else None
            self._result = None
            self._admission_rejected = False
            token = self._token
        if cover is not None:
            try:
                (start or self._start)(lambda: self._lookup(token, cover, resolve))
            except Exception:  # noqa: BLE001 - rejected work must not break status
                with self._lock:
                    if token == self._token and self._result is None:
                        self._result = (token, None)
                        self._admission_rejected = True
                        # A local scheduler refusal is not a completed artwork miss.
                        # Keep the external policy's longer retry interval intact.
                        self._retry_at = max(self._retry_at, time.monotonic() + 2.0)
        return token

    def _lookup(self, token: str, cover: Cover | ExternalCover, resolve=None) -> None:
        if not self.current(token):
            return
        import lookup_reason  # with the first lookup, not at startup
        try:
            with lookup_reason.watching() as seen:
                art = (resolve(cover, lambda: not self.current(token))
                       if resolve is not None else self._resolve(cover))
        except ProbeBusy:              # nobody looked: retry like work the scheduler refused
            with self._lock:
                if token == self._token:
                    self._result = (token, None)
                    self._admission_rejected = True
                    self._retry_at = max(self._retry_at, time.monotonic() + 2.0)
            return
        except Exception:  # noqa: BLE001
            art = None
        with self._lock:
            if token == self._token:
                self._result = (token, art)
                self._reason = seen.reason if art is None else None

    def missing(self) -> tuple[bool, str | None]:
        """Whether the current lookup ended without art, and the closed reason if one is known."""
        with self._lock:
            ended = self._cover is not None and self._result is not None and self._result[1] is None
            return ended, self._reason

    def current(self, token) -> bool:
        with self._lock:
            return self.current_locked(token)

    def request(self, token):
        """``Art``, ``False`` (looked up, none found) or ``None`` (still looking)."""
        with self._lock:
            if not self.current_locked(token) or self._result is None:
                return None
            return self._result[1] if self._result[1] is not None else False

    def current_locked(self, token) -> bool:
        return isinstance(token, str) and token == self._token and self._cover is not None


def eligible_cover(window, state) -> Cover | None:
    """The owned local file now loaded; external streams have no file to look up."""
    media = getattr(window, "media", None)
    path = getattr(media, "path", None)
    if (getattr(window, "external", True) or not state.get("active")
            or getattr(window, "session", None) is None or not isinstance(path, Path)
            or not path.is_absolute()):
        return None
    title, year = parse_title(path.name)
    import video_settings
    show = video_settings.VideoSettings.from_config(getattr(window, "cfg", None) or {}).show_cover_art
    return Cover(path, title, year, bool(getattr(media, "is_audio_only", False)), show)


def publish_room_cover(server, window, state, *, submit, embedded=None) -> None:
    """Run on the control owner. Publishes the token and parsed title; never touches disk itself."""
    cover = eligible_cover(window, state)
    bridge = getattr(server, "cover_bridge", None)
    if bridge is None and cover is not None:
        def start(work):
            submit(work, domain="background")  # no worker: the page keeps its placeholder
        bridge = server.cover_bridge = CoverBridge(start, resolve=lambda c: find_art(c, embedded=embedded))
    token = bridge.publish(cover) if bridge is not None else None
    state["cover_id"] = token
    state["cover_title"] = cover.title if cover is not None else None
    state["cover_year"] = cover.year if cover is not None else None


_SPLIT = {**dict.fromkeys(("canonical_external_art", "external_art_url", "fetch_external", "ExternalCover"),
                          "portal_cover_external"), "route": "portal_cover_route"}


def __getattr__(name: str):
    """Re-export the names split into ``portal_cover_external`` and ``portal_cover_route``."""
    if name in _SPLIT:
        import importlib
        return getattr(importlib.import_module(_SPLIT[name]), name)
    raise AttributeError(f"module 'portal_cover' has no attribute {name!r}")
