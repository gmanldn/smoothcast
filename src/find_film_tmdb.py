"""Posters and synopses for identified films from TMDB, with the owner's key (#8908).

The caller supplies the key and a TMDB-only getter, and checks consent first.
One bounded search per film, run on the shared network lane inside one budget;
late answers stay cached for the next search. A film is filled only when exactly
one result agrees on title and release year. Nothing here logs or returns the key.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import wait
import re
import secrets
import threading
import time

import external_identify
import find_availability_tmdb as tmdb
from external_art_policy import canonical_external_art

MAX_FILMS = 8
BUDGET = 2.5
DEADLINE = 6.0
TTL = 3600.0
FAULT_TTL = 60.0  # an unreachable TMDB or refused key is not asked again at once
MAX_CACHE = 256
ART_TTL = 1800.0
MAX_RECEIPTS = 256


def _plain(value) -> str:
    """TMDB overviews are plain text: drop links and control characters, bound the length."""
    if not isinstance(value, str) or len(value) > 16000:
        return ""
    text = re.sub(r"(?i)https?://\S+", "", value)
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:500]


def _match(data: dict, title: str, year: int) -> dict:
    wanted = external_identify._normal(title)
    results = data.get("results")
    hits = [row for row in (results if isinstance(results, list) else [])[:20]
            if isinstance(row, dict) and str(row.get("release_date"))[:4] == str(year)
            and wanted in (external_identify._normal(row.get("title")),
                           external_identify._normal(row.get("original_title")))]
    if len(hits) != 1:
        return {}
    found = {}
    path = hits[0].get("poster_path")
    art = canonical_external_art("https://image.tmdb.org/t/p/w500" + path) if isinstance(path, str) else None
    if art:
        found["poster_url"] = art
    text = _plain(hits[0].get("overview"))
    if text:
        found["description"] = text
    return found


def _ident(work) -> tuple | None:
    if not isinstance(work, dict) or work.get("kind") != "film" or type(work.get("year")) is not int:
        return None
    title = work.get("title")
    return (external_identify._normal(title), work["year"]) if isinstance(title, str) and title else None


class FilmDetails:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: OrderedDict = OrderedDict()
        self._pending: dict = {}

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._pending.clear()

    def _cached(self, ident):
        hit = self._cache.get(ident)
        return hit[1] if hit and hit[0] > self._clock() else None

    def _read(self, ident, title, year, key, http_get) -> None:
        url = tmdb._url("/search/movie", key, query=title, primary_release_year=year)
        data = tmdb._get_json(http_get, url, tmdb.TIMEOUT)
        with self._lock:
            ttl, found = (FAULT_TTL, {}) if data is None else (TTL, _match(data, title, year))
            self._cache[ident] = (self._clock() + ttl, found)
            while len(self._cache) > MAX_CACHE:
                self._cache.popitem(last=False)

    def _start(self, ident, work, key, http_get, runtime, scope):
        with self._lock:
            if self._cached(ident) is not None:
                return None
            future = self._pending.get(ident)
            if future is not None and not future.done():
                return future
        future = runtime.submit("network", scope, lambda _: self._read(
            ident, work["title"], work["year"], key, http_get))
        if future is not None:
            with self._lock:
                self._pending[ident] = future
                future.add_done_callback(lambda _: self._pending.pop(ident, None))
        return future

    def enrich(self, works: list, key: str, http_get, runtime, budget: float = BUDGET) -> list:
        """Copies of ``works`` with ``description``/``poster_url`` where TMDB agrees."""
        wanted = [(ident, work) for work in works if (ident := _ident(work))][:MAX_FILMS]
        if not wanted:
            return works
        scope = runtime.scope(DEADLINE)
        futures = [self._start(ident, work, key, http_get, runtime, scope) for ident, work in wanted]
        wait([future for future in futures if future is not None], timeout=budget)
        with self._lock:
            found = {ident: self._cached(ident) for ident, _ in wanted}
        return [{**work, **details} if (details := found.get(_ident(work))) else work for work in works]


class Receipts:
    """Opaque, per-session, expiring names for poster URLs the host itself chose."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: OrderedDict = OrderedDict()  # (owner, url) -> (token, expires)

    def issue(self, owner: str, url: str) -> str:
        with self._lock:
            token, _ = self._rows.pop((owner, url), (None, 0))
            token = token or secrets.token_hex(16)
            self._rows[(owner, url)] = (token, self._clock() + ART_TTL)
            while len(self._rows) > MAX_RECEIPTS:
                self._rows.popitem(last=False)
        return token

    def url_for(self, owner: str, token: str) -> str | None:
        with self._lock:
            return next((url for (who, url), (name, expires) in self._rows.items()
                         if who == owner and name == token and expires > self._clock()), None)
