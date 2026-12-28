"""Bounded reuse of prepared artwork for verified shared media content keys."""
from __future__ import annotations

import base64
import binascii
import hashlib
import time

import fingerprint
import portal_cover
import queue_metadata

MAX_BYTES = portal_cover.MAX_ART_BYTES
MAX_ENCODED = 4 * ((MAX_BYTES + 2) // 3)
MAX_PEERS = 2


def _named_art(cover):
    # Generic folder artwork may describe private siblings.
    for stem in (cover.path.stem + "-poster", cover.path.stem):
        for ext in (".jpg", ".jpeg", ".png"):
            found = portal_cover._read(cover.path.parent / (stem + ext))
            if found is not None:
                return found
    return None


def shared_artwork(indexer, key, entry, *, cache=None):
    """Never decode for a peer; export only current explicitly shared video art."""
    if fingerprint.valid_key(key) is None or entry.get("kind") != "video":
        return None
    try:
        path = indexer.resolve_path(key)
        if path is None:
            return None
        before = queue_metadata.file_fingerprint(path)
        if before is None:
            return None
        title, year = portal_cover.parse_title(path.name)
        cover = portal_cover.Cover(path, title, year, False, False)
        if cache is None:
            from portal_cover_cache import PreparedCoverCache
            cache = PreparedCoverCache()
        art = _named_art(cover) or cache.cached_generated(cover)
        if (art is None or indexer.resolve_path(key) != path
                or indexer.revalidate(key) is None
                or queue_metadata.file_fingerprint(path) != before):
            return None
        if not (art.mime in {"image/jpeg", "image/png"} and isinstance(art.data, bytes) and 0 < len(art.data) <= MAX_BYTES
                and portal_cover._sniff(art.data) == art.mime):
            return None
        return {"mime": art.mime, "sha256": hashlib.sha256(art.data).hexdigest(),
                "data": base64.b64encode(art.data).decode("ascii")}
    except Exception:  # noqa: BLE001 - artwork must not break ordinary entry revalidation
        return None


def decode_artwork(payload):
    if not isinstance(payload, dict):
        return None
    encoded = payload.get("data")
    if not isinstance(encoded, str) or not 0 < len(encoded) <= MAX_ENCODED:
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return None
    mime = portal_cover._sniff(data)
    if (mime not in {"image/jpeg", "image/png"} or mime != payload.get("mime") or len(data) > MAX_BYTES
            or hashlib.sha256(data).hexdigest() != payload.get("sha256")):
        return None
    if mime == "image/jpeg" and not data.endswith(b"\xff\xd9"):
        return None
    if mime == "image/png" and not data.endswith(b"IEND\xaeB\x60\x82"):
        return None
    return portal_cover.Art(data, mime)


def peer_artwork(mesh, cover, cancelled=lambda: False):
    """Ask at most two current holders of the exact content key, not a title."""
    if mesh is None or cover.audio or cancelled():
        return None
    try:
        before = queue_metadata.file_fingerprint(cover.path)
        if before is None:
            return None
        key = fingerprint.quick_hash(cover.path)
        if queue_metadata.file_fingerprint(cover.path) != before:
            return None
        origins = mesh._peers_with(key)[:MAX_PEERS]
    except Exception:  # noqa: BLE001 - an optional peer or closing index must not block local playback
        return None
    deadline = time.monotonic() + 4
    for origin in origins:
        if cancelled() or time.monotonic() >= deadline:
            return None
        try:
            status, body = mesh.fetcher(origin, "/mesh/library/entry/" + key,
                                        {"revalidate": "1", "artwork": "1"})
        except Exception:  # noqa: BLE001 - an optional peer or closing index must not block local playback
            continue
        if status != 200 or not isinstance(body, dict) or body.get("ok") is not True:
            continue
        image = decode_artwork(body.get("artwork"))
        if image is not None and not cancelled() and queue_metadata.file_fingerprint(cover.path) == before:
            return image
    return None
