"""Exact-identity public catalogue evidence codec, carried by ``mesh_metadata_bridge``.

Callers must independently establish permission and local sharing eligibility.
A decoded offer is an untrusted candidate, never authority to persist a fact.
"""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from external_metadata_cache import TTL, clean_record
from external_metadata_merge import TIMED_FIELDS

VERSION = 1
MAX_WIRE_BYTES = 4096
_SOURCES = frozenset({"Apple", "TVmaze", "Wikidata"})
_FIELD_KEYS = frozenset({"value", "source", "confidence", "observed_at", "expires_at"})


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _identity(record, requested):
    if not isinstance(requested, str) or not 0 < len(requested) <= 100:
        return None
    try:
        clean = clean_record(record)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    return clean if clean is not None and clean["identity_id"] == requested else None


def _field(identity, key, fact, now):
    if not isinstance(fact, dict) or fact.keys() != _FIELD_KEYS:
        return False
    value, source = fact["value"], fact["source"]
    stamp, expiry, confidence = fact["observed_at"], fact["expires_at"], fact["confidence"]
    if (not isinstance(source, str) or source not in _SOURCES
            or not _number(confidence, 0.90, 1.0)
            or not _number(stamp, max(0, now - TTL), now)
            or not _number(expiry, 0, stamp + TTL) or expiry <= now):
        return False
    if key == "runtime":
        if not _number(value, 0, 7 * 86400) or value == 0:
            return False
    elif key == "genres":
        if (not isinstance(value, list) or not 1 <= len(value) <= 3
                or any(not isinstance(item, str) or not 0 < len(item) <= 40 for item in value)):
            return False
    else:
        limit = {"description": 500, "artist": 120, "album": 120, "artwork": 2048}[key]
        if not isinstance(value, str) or not 0 < len(value) <= limit:
            return False
    checked = clean_record(dict(identity, **{key: value}, provenance={key: source}))
    if checked is None or checked[key] != value or checked["provenance"].get(key) != source:
        return False
    if key == "artwork":
        host = urlsplit(value).hostname or ""
        return ((source == "Apple" and host.endswith("-ssl.mzstatic.com"))
                or (source == "TVmaze" and host == "static.tvmaze.com"))
    return True


def build_offer(record, requested_identity, *, authorised, eligible_fields, now):
    """Offer a deterministic, bounded subset of explicitly approved fields.

    A caller can request omitted fields separately. Never truncate a value,
    change its evidence or expose cache membership or aliases.
    """
    if (authorised is not True or not isinstance(eligible_fields, frozenset)
            or not eligible_fields <= set(TIMED_FIELDS) or not _number(now, 0, 2**53 - 1)):
        return None
    identity = _identity(record, requested_identity)
    if identity is None:
        return None
    observed, expiry = record.get("observed_at"), record.get("expires_at")
    if (not _number(observed, max(0, now - TTL), now)
            or not _number(expiry, 0, observed + TTL) or expiry <= now):
        return None
    stamps, ranks = record.get("field_observed_at"), record.get("field_confidence")
    provenance = record.get("provenance")
    if not all(isinstance(item, dict) for item in (stamps, ranks, provenance)):
        return None
    # Another computer's word is not this computer's evidence: never pass it on.
    fields, hearsay = {}, record.get("mesh_fields", {})

    def encode():
        return json.dumps({"version": VERSION, "identity_id": requested_identity, "fields": fields},
                          ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")

    for key in TIMED_FIELDS:
        if key not in eligible_fields or key in hearsay:
            continue
        stamp = stamps.get(key)
        if not _number(stamp, max(0, now - TTL), now):
            continue
        fact = {"value": identity[key], "source": provenance.get(key),
                "confidence": ranks.get(key), "observed_at": stamp,
                "expires_at": min(expiry, stamp + TTL)}
        if _field(identity, key, fact, now):
            fields[key] = fact
            if len(encode()) > MAX_WIRE_BYTES:
                del fields[key]
    return encode() if fields else None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def parse_offer(body, requested_identity, local_identity, *, authorised, now):
    """Validate a bounded candidate against an independently qualified identity.

    This does not authenticate a peer, verify its facts or admit durable writes.
    The caller must enforce these separately before any persistence.
    """
    if (authorised is not True or not isinstance(body, bytes) or not 0 < len(body) <= MAX_WIRE_BYTES
            or not _number(now, 0, 2**53 - 1)):
        return None
    identity = _identity(local_identity, requested_identity)
    if identity is None:
        return None
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(doc, dict) or doc.keys() != {"version", "identity_id", "fields"}
            or type(doc["version"]) is not int or doc["version"] != VERSION
            or doc["identity_id"] != requested_identity):
        return None
    fields = doc["fields"]
    if not isinstance(fields, dict) or not fields or not fields.keys() <= set(TIMED_FIELDS):
        return None
    if not all(_field(identity, key, fact, now) for key, fact in fields.items()):
        return None
    return fields
