"""Find "Where to watch": optional TMDB key plus a bounded, cached lookup (#7708).

The key lives in one private state file and is never returned, logged or put in a
response: callers only see ``configured()``. Without a key ``providers`` answers
``[]`` and never touches the network. The lookup runs on the shared task runtime
with a scope deadline; the HTTP getter is injectable so tests never go online.
"""
from __future__ import annotations

import locale
import re
import threading
import time
from urllib.parse import urlsplit

import cache_privacy
import catalogue_https
import external_identify
import find_availability
import find_availability_tmdb as tmdb
import find_film_tmdb
import paths
import task_runtime
from store import Store

KEY_RE = re.compile(r"[A-Za-z0-9]{16,64}")
ALLOWED_HOSTS = ("themoviedb.org",)
KINDS = {"film": "film", "show": "tv"}
TTL = 600.0
EMPTY_TTL = 60.0  # the adapter hides faults as "none", so misses retry soon
MAX_CACHE = 64
MAX_CHIPS = 8
DEADLINE = 6.0
_ORDER = {"subscription": 0, "free": 1, "rent": 2, "buy": 3}


def https_get(url, *, timeout=4.0, max_bytes=tmdb.MAX_BYTES):
    """One bounded HTTPS GET to the TMDB API host: no redirects, no proxy, capped body."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != tmdb.TMDB_HOST:
        raise ValueError("TMDB only")
    # Public-only pinned DNS (link_egress.resolve_public), as the catalogue transport does.
    conn = catalogue_https._PinnedHTTPS(parts.hostname, time.monotonic() + timeout, lambda: False)
    try:
        conn.request("GET", parts.path + "?" + parts.query, headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError("TMDB status")
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise OSError("TMDB body too large")
        return body
    finally:
        conn.close()


def _country() -> str:
    try:
        region = (locale.getlocale()[0] or "").split("_")[1]
    except IndexError:
        region = ""
    return region.upper() if len(region) == 2 and region.isalpha() else "GB"


class WatchService:
    def __init__(self, path=None, *, http_get=https_get, runtime=None, clock=time.monotonic,
                 country=None):
        self._path = path
        self._http_get = http_get
        self._runtime = runtime
        self._clock = clock
        self._country = country
        self._lock = threading.Lock()
        self._cache: dict = {}
        self._films = find_film_tmdb.FilmDetails(clock)

    def _store(self) -> Store:
        return Store(self._path if self._path is not None else paths.state_dir() / "tmdb-key.json",
                     schema=None)

    def _key(self) -> str:
        value = self._store().read().get("api_key")
        return value if isinstance(value, str) and KEY_RE.fullmatch(value) else ""

    def configured(self) -> bool:
        return bool(self._key())

    def set_key(self, value) -> bool:
        """Save a key, or clear it with an empty string. Raises ValueError on a bad shape."""
        text = value.strip() if isinstance(value, str) else None
        if text is None or (text and not KEY_RE.fullmatch(text)):
            raise ValueError("That does not look like a TMDB API key.")
        path = self._path if self._path is not None else paths.state_dir() / "tmdb-key.json"
        cache_privacy.write_private_json_atomic(path, {"api_key": text} if text else {})
        with self._lock:
            self._cache.clear()
        self._films.clear()
        return bool(text)

    def search_films(self, name, cancelled, deadline):
        """Independent Find title source; never expose the configured key."""
        return find_film_tmdb.search_titles(name, self._key(), self._http_get,
                                            cancelled, deadline)

    def film_details(self, works: list) -> list:
        """Posters and synopses for film works; unchanged, and no request, with no key."""
        key = self._key()
        if not key:
            return works
        return self._films.enrich(works, key, self._http_get, self._runtime or task_runtime.shared())

    def providers(self, query, kind) -> list[dict]:
        """Provider chips ``[{provider, offer_type, link}]``; ``[]`` with no key or on any fault."""
        media = KINDS.get(kind)
        key = self._key()
        parsed = external_identify.parse(query) if media else None
        if not key or parsed is None:
            return []
        name, year, _season, _episode = parsed
        country = self._country or _country()
        ident = (name.lower(), media, year, country)
        now = self._clock()
        with self._lock:
            hit = self._cache.get(ident)
            if hit and hit[0] > now:
                return [dict(row) for row in hit[1]]
        provider = tmdb.make_provider(key, self._http_get)
        work = {"title": name, "media_type": "film" if media == "film" else "tv", "year": year}

        def run(scope):
            return find_availability.find_availability(
                work, provider, country=country, allowed_hosts=ALLOWED_HOSTS,
                timeout=tmdb.TIMEOUT, cancelled=lambda: scope.cancelled)

        runtime = self._runtime or task_runtime.shared()
        scope = runtime.scope(DEADLINE)
        future = runtime.submit("network", scope, run)
        try:
            result = future.result(timeout=DEADLINE) if future is not None else None
        except BaseException:  # noqa: BLE001 - timeouts and faults mean "no chips"
            scope.cancel()
            return []
        if result is None or result.status != "ok":
            rows: list[dict] = [] if result is not None and result.status == "none" else None
        else:
            best: dict = {}
            for offer in result.offers:
                old = best.get(offer.provider.lower())
                if old is None or _ORDER[offer.offer_type] < _ORDER[old["offer_type"]]:
                    best[offer.provider.lower()] = {"provider": offer.provider,
                                                    "offer_type": offer.offer_type, "link": offer.link}
            rows = sorted(best.values(), key=lambda r: (_ORDER[r["offer_type"]], r["provider"]))[:MAX_CHIPS]
        if rows is None:
            return []  # faults are not cached
        with self._lock:
            if len(self._cache) >= MAX_CACHE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[ident] = (now + (TTL if rows else EMPTY_TTL), rows)
        return [dict(row) for row in rows]
