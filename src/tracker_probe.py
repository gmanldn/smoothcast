"""Active health check for public HTTP(S) announce trackers (#8129).

A tracker answers a BEP 48 *scrape* for the CC-BY film Sintel's infohash: a
well-formed reply means it is **responding**; seeders or leechers in it mean it is
**returning** peers. The request carries no user data and goes through the caller's
qualified egress ``fetch``. UDP trackers cannot be reached that way and stay unchecked.
"""
from __future__ import annotations

import time
from urllib.parse import quote_from_bytes, urlsplit

import tracker_book

PROBE_INFOHASH = bytes.fromhex("08ada5a7a6183aae1e09d831df6748d566095a10")  # Sintel, CC-BY
MAX_REPLY = 16 * 1024
PER_RUN = 6


def scrape_url(announce: str) -> str | None:
    parts = urlsplit(announce)
    if parts.scheme not in ("http", "https") or not parts.path.endswith("/announce"):
        return None
    path = parts.path[:-len("announce")] + "scrape"
    return f"{parts.scheme}://{parts.netloc}{path}?info_hash={quote_from_bytes(PROBE_INFOHASH)}"


def parse_scrape(raw: bytes) -> int | None:
    """Peers named for the probe hash (0 when unknown to the tracker); None if not a scrape reply."""
    import link_acquisition
    try:
        parser = link_acquisition._Bencode(raw)
        root = parser.read()
        if parser.pos != len(raw) or not isinstance(root, dict) or b"failure reason" in root:
            return None
        files = root.get(b"files")
        if not isinstance(files, dict):
            return None
        row = files.get(PROBE_INFOHASH)
        if not isinstance(row, dict):
            return 0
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


def probe_due(fetch, book: tracker_book.Book | None = None, *, limit: int = PER_RUN) -> int:
    """Check the least recently probed scrapable trackers; returns how many were checked."""
    book = book or tracker_book.Book()
    checked = 0
    for url in book.due_for_probe(limit * 4):
        if checked >= limit:
            break
        if scrape_url(url) is None:
            continue
        ok, peers, millis = probe(fetch, url)
        book.record_probe(url, ok=ok, peers=peers, millis=millis)
        checked += 1
    return checked
