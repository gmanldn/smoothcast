"""Admission of a reviewed publisher's hash manifest into the public catalogue (#9186).

A manifest is untrusted bytes. Nothing reaches the catalogue unless its publisher
is enrolled by the caller, the entry carries an accepted licence and typed v1
infohash, and metainfo matching that hash is well formed and not private. This
module opens no socket and reads no payload: the caller supplies ``fetch``.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field

import bencode_lite
import magnet_catalogue
from task_runtime import Scope
from torrent_metadata_cache import MetadataCache

MAX_MANIFEST_BYTES = 256 * 1024
MAX_ITEMS = 100


@dataclass(frozen=True)
class Result:
    admitted: int = 0
    rejected: dict = field(default_factory=dict)  # reason -> count


def _parse(data: object, enrolled) -> tuple[str, list]:
    if not isinstance(data, bytes) or len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("manifest size")
    try:
        doc = json.loads(data.decode("utf-8"))
    except RecursionError:
        raise ValueError("manifest nesting") from None
    if not isinstance(doc, dict) or doc.get("version") != 1:
        raise ValueError("manifest version")
    publisher, items = doc.get("publisher"), doc.get("items")
    if not isinstance(publisher, str) or publisher not in enrolled:
        raise ValueError("publisher is not enrolled")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError("manifest items")
    return publisher, items


def _entry(item: object) -> tuple[str, dict] | str:
    """``(infohash, catalogue row)``, or the reason the entry is refused."""
    if not isinstance(item, dict):
        return "malformed"
    typed = item.get("infohash")
    if not isinstance(typed, dict) or typed.get("type") != "btih":
        return "infohash"
    digest = magnet_catalogue.identity(typed.get("value"))
    if digest is None:
        return "infohash"
    title, licence = item.get("title"), item.get("license")
    if not isinstance(title, str) or not 1 <= len(title) <= 200 or not title.isprintable():
        return "malformed"
    if not isinstance(licence, str) or len(licence) > 256 or not magnet_catalogue._LICENSE.fullmatch(licence):
        return "unlicensed"
    key = digest.hex()
    return key, {"id": key, "title": title, "license": licence, "kind": item.get("kind")}


def payload_size(info: bytes) -> int | None:
    """Total size named by a well-formed, non-private v1 info dictionary."""
    try:
        parser = bencode_lite.Bencode(info)
        meta = parser.read()
    except (ValueError, TypeError, RecursionError, IndexError, OverflowError):
        return None
    if parser.pos != len(info) or not isinstance(meta, dict) or meta.get(b"private", 0) != 0:
        return None
    name, piece, pieces = meta.get(b"name"), meta.get(b"piece length"), meta.get(b"pieces")
    if not (isinstance(name, bytes) and name and type(piece) is int and piece > 0
            and isinstance(pieces, bytes) and pieces and len(pieces) % 20 == 0):
        return None
    files = meta.get(b"files", [meta])
    if not isinstance(files, list):
        return None
    lengths = [f.get(b"length") if isinstance(f, dict) else None for f in files]
    if not all(type(n) is int and n >= 0 for n in lengths):
        return None
    total = sum(lengths)
    return total if 0 < total <= 2**63 - 1 else None


def _resolve(key: str, fetch, cache: MetadataCache, scope: Scope) -> int | None:
    def admissible(infohash):
        try:
            info = fetch(infohash, scope)
        except Exception:  # noqa: BLE001 - one unreachable entry must not fail the manifest
            return None
        # Refused metainfo never enters the cache, which mesh peers can be served from.
        if scope.cancelled or not isinstance(info, bytes) or payload_size(info) is None:
            return None
        return info

    info = cache.resolve(key, admissible)
    return None if info is None else payload_size(info)


def admit(data: bytes, *, enrolled, fetch, cache: MetadataCache,
          catalogue: magnet_catalogue.Catalogue, scope: Scope) -> Result:
    """Verify then record one manifest; cancellation raises before any catalogue write.

    ``fetch(infohash, scope)`` returns raw info-dictionary bytes or ``None``.
    A malformed manifest or unenrolled publisher raises ``ValueError``.
    """
    publisher, items = _parse(data, enrolled)
    rejected: Counter = Counter()
    seen: set[str] = set()
    rows = []
    for item in items:
        scope.check()
        entry = _entry(item)
        if isinstance(entry, str):
            rejected[entry] += 1
            continue
        key, row = entry
        if key in seen:
            rejected["duplicate"] += 1
            continue
        seen.add(key)
        size = _resolve(key, fetch, cache, scope)
        if size is None:
            rejected["unverified"] += 1
            continue
        rows.append({**row, "size": size})
    scope.check()
    admitted = catalogue.observe(publisher, rows)
    if admitted < len(rows):
        rejected["refused"] += len(rows) - admitted
    return Result(admitted, dict(rejected))
