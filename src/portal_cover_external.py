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
    if _static_webp(data):
        return "image/webp"
    return None


def _static_webp(data: bytes) -> bool:
    """Bound static WebP canvas dimensions and reject inconsistent RIFF chunks.

    This is admission validation, not a substitute for the browser's decoder.
    A small compressed body must not advertise an enormous or animated canvas.
    """
    if (not 20 <= len(data) <= MAX_ART_BYTES or data[:4] != b"RIFF"
            or data[8:12] != b"WEBP" or int.from_bytes(data[4:8], "little") + 8 != len(data)):
        return False
    offset = 12
    canvas = dimensions = None
    seen: set[bytes] = set()
    while offset < len(data):
        if offset + 8 > len(data) or len(seen) >= 6:
            return False
        tag = data[offset:offset + 4]
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        start = offset + 8
        end = start + size
        following = end + (size & 1)
        if (not size or following > len(data) or tag in seen
                or (size & 1 and data[end] != 0)):
            return False
        if tag == b"VP8X":
            if seen or size != 10 or data[start] & 0xC3 or data[start + 1:start + 4] != b"\0\0\0":
                return False
            canvas = (1 + int.from_bytes(data[start + 4:start + 7], "little"),
                      1 + int.from_bytes(data[start + 7:start + 10], "little"))
        elif tag == b"VP8L":
            if dimensions is not None or size < 6 or data[start] != 0x2F:
                return False
            bits = int.from_bytes(data[start + 1:start + 5], "little")
            if bits >> 29:
                return False
            dimensions = (1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF))
        elif tag == b"VP8 ":
            if (dimensions is not None or size < 11 or data[start] & 1
                    or data[start + 3:start + 6] != b"\x9d\x01\x2a"):
                return False
            dimensions = (int.from_bytes(data[start + 6:start + 8], "little") & 0x3FFF,
                          int.from_bytes(data[start + 8:start + 10], "little") & 0x3FFF)
        elif tag not in {b"ICCP", b"ALPH", b"EXIF", b"XMP "} or canvas is None:
            return False
        seen.add(tag)
        offset = following
    if dimensions is None or (canvas is not None and canvas != dimensions):
        return False
    if canvas is None and len(seen) != 1:
        return False
    width, height = dimensions
    return 0 < width <= 4096 and 0 < height <= 4096 and width * height <= 8_000_000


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
