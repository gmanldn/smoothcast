"""External-stream cover art for the web live pane (#3970). GTK-free.

Fixed public image-CDN identities only, fetched through the qualified
isolated worker. Split from ``portal_cover``, which still re-exports these
names; the lookup bridge and local-file art stay there.
"""
from __future__ import annotations

import re
import time
from typing import NamedTuple
from urllib.parse import urlsplit

MAX_ART_BYTES = 1_572_864


class Art(NamedTuple):
    data: bytes
    mime: str


def _sniff(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


class ExternalCover(NamedTuple):
    url: str
    title: str
    year: int | None
    receiver: str
    query: tuple | None = None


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
