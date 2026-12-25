"""Active health check for public HTTPS announce trackers (#8129).

A tracker answers a BEP 48 *scrape* for the CC-BY film Sintel's infohash: a
well-formed reply means it is **responding**; seeders or leechers in it mean it is
**returning** peers. The request carries no user data and goes through the caller's
qualified egress ``fetch``, which speaks HTTPS only. UDP and plain HTTP trackers cannot be
reached that way: they are still used, and stay unchecked.
"""
from __future__ import annotations

import time
from urllib.parse import quote_from_bytes, urlsplit

import bencode_lite

PROBE_INFOHASH = bytes.fromhex("08ada5a7a6183aae1e09d831df6748d566095a10")  # Sintel, CC-BY
MAX_REPLY = 16 * 1024
PER_RUN = 6
SCRAPE_BATCH = 40  # infohashes in one scrape: a short URL and a reply well inside MAX_REPLY


def scrape_url(announce: str, infohash: bytes = PROBE_INFOHASH) -> str | None:
    parts = urlsplit(announce)
    if parts.scheme != "https" or not parts.path.endswith("/announce"):
        return None
    path = parts.path[:-len("announce")] + "scrape"
    return f"{parts.scheme}://{parts.netloc}{path}?info_hash={quote_from_bytes(infohash)}"


def parse_scrape(raw: bytes, infohash: bytes = PROBE_INFOHASH, *, seeds_only: bool = False) -> int | None:
    """Health: absent hash means no peers; seed count requires an explicit valid complete field."""
    try:
        parser = bencode_lite.Bencode(raw)
        root = parser.read()
        if parser.pos != len(raw) or not isinstance(root, dict) or b"failure reason" in root:
            return None
        files = root.get(b"files")
        if not isinstance(files, dict):
            return None
        row = files.get(infohash)
        if not isinstance(row, dict):
            return None if seeds_only else 0
        if seeds_only:
            complete = row.get(b"complete")
            return complete if type(complete) is int and complete >= 0 else None
        return sum(max(0, row.get(key, 0)) for key in (b"complete", b"incomplete")
                   if type(row.get(key, 0)) is int)
    except (ValueError, IndexError):
        return None


def probe(fetch, url: str) -> tuple[bool, int, int]:
    """(responding, peers, milliseconds) for one tracker; never raises."""
    target = scrape_url(url)
    if target is None:
        return False, 0, 0
    started = time.monotonic()
    try:
        raw = fetch(target, MAX_REPLY)
    except Exception:  # noqa: BLE001 - an unreachable tracker is a result, not an error
        return False, 0, int((time.monotonic() - started) * 1000)
    peers = parse_scrape(raw) if isinstance(raw, bytes) else None
    return peers is not None, peers or 0, int((time.monotonic() - started) * 1000)


def probe_due(fetch, book, *, limit: int = PER_RUN, cancelled=lambda: False) -> int:
    """Check the least recently probed scrapable trackers; returns how many were checked."""
    checked = 0
    for url in book.due_for_probe(limit * 4):
        if checked >= limit or cancelled():
            break
        if scrape_url(url) is None:
            continue
        ok, peers, millis = probe(fetch, url)
        if cancelled():
            break
        book.record_probe(url, ok=ok, peers=peers, millis=millis)
        checked += 1
    return checked


def probe_owner(fetch, book, owner, *, force: bool = False, before: float = float("inf"),
                cancelled=lambda: False) -> int:
    """Check the owner's own scrapable trackers (#9559); returns how many were checked.

    ``force`` checks now (the owner pressed Test) all not checked since ``before``, by
    default every one; otherwise only those not checked for a while. The longest unchecked
    go first. A tracker that cannot be scraped is never due: it stays "not measured" and
    is still used.
    """
    due = book.owner_due_for_probe(owner, before=before if force else None)
    checked = 0
    for url in due:
        if cancelled():
            break
        ok, peers, millis = probe(fetch, url)
        if cancelled():
            break
        book.record_probe(url, ok=ok, peers=peers, millis=millis, owner=owner)
        checked += 1
    return checked


def seeders(fetch, trackers, infohash_hex: str, *, tries: int = 2) -> int | None:
    """First positive scrape; retain explicit zero only if no positive reply within budget."""
    try:
        infohash = bytes.fromhex(infohash_hex)
    except ValueError:
        return None
    if len(infohash) != 20:
        return None
    asked = 0
    zero_seen = False
    for url in trackers:
        target = scrape_url(url, infohash)
        if target is None:
            continue
        asked += 1
        try:
            raw = fetch(target, MAX_REPLY)
        except Exception:  # noqa: BLE001 - try the next tracker
            raw = None
        count = parse_scrape(raw, infohash, seeds_only=True) if isinstance(raw, bytes) else None
        if count is not None:
            if count > 0:
                return count
            zero_seen = True
        if asked >= tries:
            break
    return 0 if zero_seen else None


def seeders_many(fetch, trackers, hashes, *, tries: int = 2) -> dict[str, int]:
    """Measured seeders for many infohashes, asking one BEP 48 scrape for all of them.

    Each tracker is only asked for the hashes still without a positive count. A tracker
    which answers one hash per request, or refuses several, is noticed, and the rest are
    asked one at a time.
    Hashes nobody answered for are left out: unknown, not zero.
    """
    wanted = {}
    for name in hashes:
        try:
            raw_hash = bytes.fromhex(name)
        except ValueError:
            continue
        if len(raw_hash) == 20:
            wanted[name] = raw_hash
    counts: dict[str, int] = {}
    asked = most = 0
    for url in trackers:
        missing = [name for name in wanted if not counts.get(name)]
        if not missing or asked >= tries:
            break
        target = scrape_url(url, wanted[missing[0]])
        if target is None:
            continue
        asked += 1
        target += "".join(f"&info_hash={quote_from_bytes(wanted[name])}" for name in missing[1:])
        try:
            raw = fetch(target, MAX_REPLY)
        except Exception:  # noqa: BLE001 - try the next tracker
            continue
        answered = 0
        for name in missing:
            count = parse_scrape(raw, wanted[name], seeds_only=True) if isinstance(raw, bytes) else None
            if count is not None:
                answered += 1
                counts[name] = max(count, counts.get(name, 0))
        most = max(most, answered if len(missing) > 1 else 2)
    if asked and most <= 1:  # no tracker showed it takes several (or refused the request)
        for name in wanted:
            if name not in counts:
                count = seeders(fetch, trackers, name, tries=tries)
                if count is not None:
                    counts[name] = count
    return counts
