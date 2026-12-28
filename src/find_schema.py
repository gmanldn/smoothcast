"""Canonical discovery-result schema for Find (#2070, slice 1).

One honest shape for every Find result - local copies, authorised catalogue
entries and torrent variants - so later slices can group, filter and rank them
without inventing data. The owner rule is strict: a seed count is only a seed
count when it was measured. Catalogue download counts, leecher counts, DHT peer
discovery and unknown values keep their provenance but are never promoted to
seeds. Pure, GTK-free and I/O-free: nothing here fetches or trusts a URL.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import math
import re
from typing import Iterable
from urllib.parse import parse_qs, urlsplit

MEDIA_KINDS = ("book", "film", "music", "show")
UNKNOWN_KIND = "unknown"
CATEGORY_ORDER = MEDIA_KINDS
# A measured count older than this is stale evidence, not a current number.
FRESH_SECONDS = 900
# Provenance of a recorded seed value. Only ``observed`` is a measured count.
SEED_PROVENANCE = ("observed", "provider", "catalogue", "dht", "unknown")
OBSERVED = "observed"
AVAILABILITY = ("available", "unavailable", "stale", "unknown", "discovery-only")

_HEX40 = re.compile(r"[0-9a-fA-F]{40}\Z")
_BASE32 = re.compile(r"[A-Za-z2-7]{32}\Z")

_KIND_ALIASES = {
    "book": "book", "books": "book", "text": "book", "texts": "book",
    "ebook": "book", "ebooks": "book", "audiobook": "book", "audiobooks": "book",
    "film": "film", "films": "film", "movie": "film", "movies": "film", "video": "film",
    "music": "music", "audio": "music", "song": "music", "songs": "music",
    "album": "music", "albums": "music", "soundtrack": "music",
    "show": "show", "shows": "show", "tv": "show", "tvshows": "show",
    "series": "show", "episode": "show", "episodes": "show",
}


@dataclass(frozen=True)
class FindResult:
    """Metadata for one Find result; never a claim that it is available or safe."""

    key: str
    title: str
    kind: str
    source: str
    work: str = ""
    infohash: str | None = None
    size: int | None = None
    format: str | None = None
    licence: str | None = None
    seeders: int | None = None
    seeders_observed_at: float | None = None
    seed_provenance: str = "unknown"
    availability: str = "unknown"


def normalise_kind(raw: object) -> str:
    """Map a provider mediatype to a Find category, else the unknown fallback."""
    if not isinstance(raw, str):
        return UNKNOWN_KIND
    return _KIND_ALIASES.get(raw.strip().casefold(), UNKNOWN_KIND)


def canonical_infohash(raw: object) -> str | None:
    """Return a validated lower-case 40-hex infohash, or None.

    Accepts hex (either case) and the base32 form, with or without a
    ``urn:btih:``/``btih:`` prefix, or inside a magnet URI. Anything else is
    rejected rather than stored, so dedupe and acquisition never trust a bad hash.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.casefold().startswith("magnet:"):
        if len(text) > 1500 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text):
            return None
        try:
            uri = urlsplit(text)
            if uri.netloc or uri.path or uri.fragment:
                return None
            exact = parse_qs(uri.query, keep_blank_values=True, max_num_fields=80).get("xt", [])
        except ValueError:
            return None
        if len(exact) != 1 or not exact[0].casefold().startswith("urn:btih:"):
            return None
        text = exact[0]
    for prefix in ("urn:btih:", "btih:"):
        if text.casefold().startswith(prefix):
            text = text[len(prefix):]
            break
    if _HEX40.fullmatch(text):
        return text.casefold()
    if _BASE32.fullmatch(text):
        try:
            decoded = base64.b32decode(text.upper())
        except (binascii.Error, ValueError):
            return None
        return decoded.hex() if len(decoded) == 20 else None
    return None


def _instant(value: object) -> float | None:
    """Epoch seconds from a positive finite number or an ISO-8601 string."""
    if type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if number > 0 and math.isfinite(number) else None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            stamp = parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
        return stamp if stamp > 0 and math.isfinite(stamp) else None
    return None


def seed_observation(seeders: object, observed_at: object,
                     provenance: str = OBSERVED) -> tuple[int | None, float | None, str]:
    """Apply the seed-honesty rule to one reported value.

    Returns ``(seeders, observed_at, provenance)``. A number survives only when
    it was measured (``observed``) and timestamped; every other provenance keeps
    its label with a null count, so the UI can show an honest badge instead of an
    invented seed number (#2070).
    """
    label = provenance if provenance in SEED_PROVENANCE else "unknown"
    if label != OBSERVED:
        return None, None, label
    if type(seeders) is not int or seeders < 0:
        return None, None, "unknown"
    at = _instant(observed_at)
    if at is None:
        return None, None, "unknown"
    return seeders, at, OBSERVED


def expire_seeds(row: dict, now: float) -> dict:
    """Keep only valid, current measured seed counts in cached results."""
    count, at, label = seed_observation(row.get("seeders"), row.get("seeders_observed_at"),
                                        row.get("seed_provenance", "unknown"))
    if at is not None and not 0 <= now - at <= FRESH_SECONDS:
        count, at, label = None, None, "unknown"
    if (count, at, label) == (row.get("seeders"), row.get("seeders_observed_at"),
                              row.get("seed_provenance", "unknown")):
        return row
    return {**row, "seeders": count, "seeders_observed_at": at, "seed_provenance": label}


def availability_status(seeders: int | None, observed_at: float | None, *,
                        now: float, discovery_only: bool = False) -> str:
    """Honest availability: discovery-only, stale, unknown, available or zero."""
    if discovery_only:
        return "discovery-only"
    if seeders is None or observed_at is None or observed_at > now:
        return "unknown"
    if now - observed_at > FRESH_SECONDS:
        return "stale"
    return "available" if seeders > 0 else "unavailable"


def _text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] or None


def canonical_work(title: str) -> str:
    """Fold a title to a comparison key, so releases of one work can group."""
    return " ".join(re.findall(r"[^\W_]+", str(title).casefold()))


def _size(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2 ** 53 - 1 else None


def normalise_result(raw: object, *, now: float,
                     discovery_only: bool = False) -> FindResult:
    """Build a FindResult from untrusted provider metadata without raising."""
    data = raw if isinstance(raw, dict) else {}
    title = _text(data.get("title") or data.get("name"), 300) or "Untitled"
    kind = normalise_kind(data.get("kind") or data.get("mediatype") or data.get("type"))
    source = _text(data.get("source"), 80) or "unknown"
    infohash = canonical_infohash(
        data.get("infohash") or data.get("hash") or data.get("magnet"))
    seeders, observed_at, provenance = seed_observation(
        data.get("seeders", data.get("seeds")),
        data.get("seeders_observed_at") or data.get("observed_at"),
        data.get("seed_provenance") or "unknown")
    if observed_at is not None and observed_at > now:
        seeders, observed_at, provenance = None, None, "unknown"
    size = next((n for field in ("size", "length", "selected_size")
                 if (n := _size(data.get(field))) is not None), None)
    return FindResult(
        key=_text(data.get("key"), 200) or (f"bt:{infohash}" if infohash else ""),
        title=title, kind=kind, source=source,
        work=_text(data.get("work"), 300) or canonical_work(title),
        infohash=infohash,
        size=size,
        format=_text(data.get("format"), 40),
        licence=_text(data.get("licence") or data.get("license"), 300),
        seeders=seeders, seeders_observed_at=observed_at, seed_provenance=provenance,
        availability=availability_status(seeders, observed_at, now=now,
                                         discovery_only=discovery_only))


def _seed_rank(result: FindResult) -> tuple[int, float, int]:
    # Prefer the newest measurement, not the largest historical count.
    if (result.seed_provenance == OBSERVED and result.seeders is not None
            and result.seeders_observed_at is not None):
        return (2, result.seeders_observed_at, result.seeders)
    return (0, 0.0, 0)


def _stronger(candidate: FindResult, current: FindResult) -> bool:
    return ((_seed_rank(candidate), bool(candidate.licence), candidate.size is not None)
            > (_seed_rank(current), bool(current.licence), current.size is not None))


def dedupe(results: Iterable[FindResult]) -> list[FindResult]:
    """Collapse entries sharing a validated infohash; never merge by title.

    Distinct releases have distinct hashes, so two rows with the same title but
    different hashes both survive. Where one hash arrives from several providers,
    the strongest evidence keeps the first-seen position.
    """
    out: list[FindResult] = []
    seat: dict[str, int] = {}
    for result in results:
        if not result.infohash:
            out.append(result)
        elif result.infohash not in seat:
            seat[result.infohash] = len(out)
            out.append(result)
        elif _stronger(result, out[seat[result.infohash]]):
            current = out[seat[result.infohash]]
            out[seat[result.infohash]] = replace(result, key=current.key)
    return out


def _fresh(result: FindResult, now: float) -> bool:
    return (result.seed_provenance == OBSERVED and result.seeders is not None
            and result.seeders_observed_at is not None
            and 0 <= now - result.seeders_observed_at <= FRESH_SECONDS)


def order_results(results: Iterable[FindResult], *, now: float) -> list[FindResult]:
    """Fresh measured seeds first, then stale/unknown, with a stable tie-break."""
    def rank(result: FindResult) -> tuple[int, int]:
        if _fresh(result, now):
            return (0, -result.seeders)
        if (result.seed_provenance == OBSERVED and result.seeders is not None
                and result.seeders_observed_at is not None and result.seeders_observed_at <= now):
            return (1, -result.seeders)
        return (2, 0)
    return sorted(results, key=lambda r: (*rank(r), r.key or r.title.casefold()))


def group_by_kind(results: Iterable[FindResult], *,
                  now: float) -> list[tuple[str, list[FindResult]]]:
    """Ordered categories for the Find UI; an explicit fallback only if needed."""
    buckets: dict[str, list[FindResult]] = {kind: [] for kind in CATEGORY_ORDER}
    other: list[FindResult] = []
    for result in order_results(results, now=now):
        (buckets[result.kind] if result.kind in buckets else other).append(result)
    groups = [(kind, buckets[kind]) for kind in CATEGORY_ORDER]
    if other:
        groups.append((UNKNOWN_KIND, other))
    return groups
