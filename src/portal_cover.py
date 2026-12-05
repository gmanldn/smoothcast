"""Cover art for the web live pane's preview window (#3254). GTK-free.

When a local movie, show or track loads the control owner publishes only an
opaque ``cover_id`` plus a parsed title and year. A background worker then
looks the art up ON THE HOST'S OWN FILES (a poster beside the file, or the
track's embedded picture) and the browser fetches it with ``POST /api/cover``.
Local files never leave the host. External playback can use fixed public image
CDN identities through the qualified metadata worker when the relevant owner
lookup policy is enabled. No client path or arbitrary URL is accepted, lookup
is bounded and a miss is a normal answer, never a playback delay.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
from threading import Lock
import time
from urllib.parse import urlsplit
from typing import NamedTuple

from portal_errors import PortalRequestError

MAX_ART_BYTES = 1_572_864
_STEMS = ("poster", "folder", "cover", "front", "movie", "thumb")
_EXTS = (".jpg", ".jpeg", ".png")
_NOISE = re.compile(
    r"\b(?:\d{3,4}p|4k|uhd|hdr\d*|web[- .]?(?:rip|dl)|blu[- .]?ray|bdrip|brrip|dvdrip|hdtv|x26[45]|h[. ]?26[45]|"
    r"hevc|aac\d*|ac3|dts|remux|proper|repack|extended|unrated)\b.*$", re.I)
_EPISODE = re.compile(r"\bS(\d{1,3})E(\d{1,3})\b.*$", re.I)
_YEAR = re.compile(r"[\s.(\[_-]((?:19|20)\d\d)(?=[\s.)\]_-]|$)")


class Art(NamedTuple):
    data: bytes
    mime: str


class Cover(NamedTuple):
    path: Path
    title: str
    year: int | None
    audio: bool
    embedded: bool


class ExternalCover(NamedTuple):
    url: str
    title: str
    year: int | None
    receiver: str


def canonical_external_art(url: object) -> str | None:
    """Only fixed image-CDN paths; strip all query strings and reject credentials."""
    if not isinstance(url, str) or len(url) > 2048:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (parts.scheme != "https" or not host or parts.netloc != host
                or parts.username or parts.password or parts.port is not None):
            return None
    except ValueError:
        return None
    if host == "i.ytimg.com":
        match = re.fullmatch(r"/vi/([A-Za-z0-9_-]{11})/(?:default|mqdefault|hqdefault|sddefault|maxresdefault|[0-3])\.jpg", parts.path)
        if match:
            return f"https://i.ytimg.com/vi/{match.group(1)}/hqdefault.jpg"
    if host == "image.tmdb.org":
        match = re.fullmatch(r"/t/p/(?:w185|w342|w500|w780|original)/([A-Za-z0-9_-]{1,160}\.jpg)", parts.path)
        if match:
            return f"https://image.tmdb.org/t/p/w500/{match.group(1)}"
    if host == "static.tvmaze.com" and re.fullmatch(
            r"/uploads/images/(?:medium_portrait|medium_landscape|original_untouched)/[0-9]{1,10}/[0-9]{1,12}\.jpg",
            parts.path):
        return f"https://static.tvmaze.com{parts.path}"
    return None


def external_art_url(info: dict) -> str | None:
    """Exact public YouTube ID, otherwise a narrowly validated reported image."""
    from playback_state import external_video_identity
    video = external_video_identity(info)
    if video:
        return f"https://i.ytimg.com/vi/{video}/hqdefault.jpg"
    metadata = info.get("media_metadata")
    images = metadata.get("images") if isinstance(metadata, dict) else None
    for image in images[:8] if isinstance(images, list) else ():
        url = canonical_external_art(image.get("url")) if isinstance(image, dict) else None
        if url:
            return url
    return None


def fetch_external(cover: ExternalCover, provider, cancelled) -> Art | None:
    """Fetch only canonical public thumbnails through qualified isolation."""
    url = canonical_external_art(cover.url)
    launcher = getattr(provider, "launcher", None)
    curl = getattr(provider, "archive_curl", None)
    if not url or url != cover.url or not launcher or not curl or cancelled():
        return None
    import link_sandbox_probe
    from link_acquisition import _archive_fetch
    if not link_sandbox_probe.is_verified(launcher, {"curl": curl}):
        return None
    try:
        data = _archive_fetch(launcher, curl, url, MAX_ART_BYTES, cancelled,
                              time.monotonic() + 6)
    except (OSError, ValueError):
        return None
    mime = _sniff(data) if isinstance(data, bytes) and len(data) <= MAX_ART_BYTES else None
    return Art(data, mime) if mime and not cancelled() else None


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


def _sniff(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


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


def find_art(cover: Cover, *, embedded=None) -> Art | None:
    """Sidecar, embedded audio art or one bounded non-black video still."""
    folder, stem = cover.path.parent, cover.path.stem
    names = [f"{stem}-poster", stem] + list(_STEMS)
    for name in names:
        for ext in _EXTS:
            art = _read(folder / (name + ext))
            if art is not None:
                return art
    # No artwork: decode only once, on the existing bounded cover worker.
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
    except Exception:  # noqa: BLE001 - a miss is normal; never fail the room
        return None
    mime = _sniff(data) if isinstance(data, bytes) and len(data) <= MAX_ART_BYTES else None
    return Art(data, mime) if mime else None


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

    def publish(self, cover: Cover | ExternalCover | None, *, start=None, resolve=None,
                retry_after: float = 0.0) -> str | None:
        with self._lock:
            if cover == self._cover:
                if (cover is None or retry_after <= 0 or self._result is None
                        or self._result[1] is not None or self._attempts >= 3
                        or time.monotonic() < self._retry_at):
                    return self._token
            else:
                self._attempts = 0
            self._attempts += 1
            self._retry_at = time.monotonic() + retry_after
            self._cover = cover
            self._token = secrets.token_hex(16) if cover is not None else None
            self._result = None
            token = self._token
        if cover is not None:
            try:
                (start or self._start)(lambda: self._lookup(token, cover, resolve))
            except Exception:  # noqa: BLE001 - rejected work must not break status
                with self._lock:
                    if token == self._token:
                        self._result = (token, None)
        return token

    def _lookup(self, token: str, cover: Cover | ExternalCover, resolve=None) -> None:
        if not self.current(token):
            return
        try:
            art = (resolve(cover, lambda: not self.current(token))
                   if resolve is not None else self._resolve(cover))
        except Exception:  # noqa: BLE001
            art = None
        with self._lock:
            if token == self._token:
                self._result = (token, art)

    def current(self, token) -> bool:
        with self._lock:
            return isinstance(token, str) and token == self._token and self._cover is not None

    def request(self, token):
        """``Art``, ``False`` (looked up, none found) or ``None`` (still looking)."""
        with self._lock:
            if not self.current_locked(token):
                return None
            if self._result is None:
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
    audio = bool(getattr(media, "is_audio_only", False))
    cfg = getattr(window, "cfg", None) or {}
    import video_settings
    return Cover(path, title, year, audio, video_settings.VideoSettings.from_config(cfg).show_cover_art)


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


def route(handler, method, path) -> bool:
    """POST /api/cover: 200 image, 202 still looking, 404 no art, 409 media changed."""
    if path != "/api/cover":
        return False
    if method != "POST":
        handler._error(405, "Method not allowed")
        return True
    if not handler._client_compatible():
        return True
    if not handler._authorized(path, method, csrf=True) or handler._throttle("read"):
        return True
    try:
        body = handler._body()
    except PortalRequestError as exc:
        handler._exception_error(exc)
        return True
    token = body.get("cover_id")
    if set(body) - {"cover_id"} or not isinstance(token, str) or len(token) != 32:
        handler._error(400, "Invalid cover request")
        return True
    bridge = getattr(handler.server, "cover_bridge", None)
    if bridge is None or not bridge.current(token):
        handler._error(409, "Playback changed")
        return True
    found = bridge.request(token)
    if not bridge.current(token):
        handler._error(409, "Playback changed")
    elif found is None:
        handler._send(202, {"ok": True, "pending": True})
    elif found is False:
        handler._error(404, "No cover art")
    else:
        handler._send(200, found.data, content_type=found.mime)
    return True
