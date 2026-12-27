"""One committed room event as a checksummed journal line (split from room_journal, #9375)."""
from __future__ import annotations

import json
import zlib

import room_store

MAX_RECORD_BYTES = 4096
_FIELDS = ("seq", "kind", "item", "title", "index", "key")
_KINDS = frozenset((room_store.ADD, room_store.REMOVE, room_store.MOVE, room_store.CLEAR))


def encode(event: room_store.Event, key: str) -> bytes:
    """One checksummed JSON line for a committed event and its idempotency key."""
    fields = {name: getattr(event, name) for name in _FIELDS if name != "key"}
    fields["key"] = key
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return b"%08x %s\n" % (zlib.crc32(payload), payload)


def unique_object(pairs):
    """A valid checksum must not legitimise ambiguous JSON fields."""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate journal JSON key")
    return obj


# Reused: building a decoder per line was a fifth of a 10,000-record recovery.
_JSON = json.JSONDecoder(object_pairs_hook=unique_object)


def decode(line: bytes) -> tuple[room_store.Event, str] | None:
    if not line or len(line) > MAX_RECORD_BYTES:
        return None
    crc_hex, _, payload = line.partition(b" ")
    if not payload:
        return None
    try:
        crc = int(crc_hex, 16)
    except ValueError:
        return None
    if zlib.crc32(payload) != crc:
        return None
    try:
        fields = _JSON.decode(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, dict) or set(fields) != set(_FIELDS):
        return None
    if not (type(fields["seq"]) is int and type(fields["kind"]) is str
            and type(fields["item"]) is str and type(fields["title"]) is str
            and type(fields["index"]) is int and type(fields["key"]) is str):
        return None
    kind = fields["kind"]
    if kind not in _KINDS or (kind != room_store.CLEAR and not fields["item"]):
        return None  # a checksummed record the store could never have committed
    event = room_store.Event(fields["seq"], fields["kind"], fields["item"],
                             fields["title"], fields["index"])
    return event, fields["key"]
