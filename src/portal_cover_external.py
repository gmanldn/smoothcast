"""External-stream cover art for the web live pane (#3970). GTK-free.

Fixed public image-CDN identities only, fetched through the qualified
isolated worker. Split from ``portal_cover``, which still re-exports these
names; the lookup bridge and local-file art stay there.
"""
from __future__ import annotations

import time
from typing import NamedTuple
from external_art_policy import canonical_external_art as canonical_external_art

MAX_ART_BYTES = 1_572_864


class Art(NamedTuple):
    data: bytes
    mime: str


def _sniff(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    # WebP is a bounded RIFF raster, not arbitrary RIFF or active content.
    if (len(data) >= 20 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
            and int.from_bytes(data[4:8], "little") + 8 == len(data)
            and data[12:16] in {b"VP8 ", b"VP8L", b"VP8X"}):
        size = int.from_bytes(data[16:20], "little")
        if 0 < size and 20 + size + (size & 1) <= len(data):
            return "image/webp"
    return None


class ExternalCover(NamedTuple):
    url: str
    title: str
    year: int | None
    receiver: str
    query: tuple | None = None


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
