"""Find search completion (#8909): local titles first, then Wikidata film names.

Pure apart from the ``fetch`` it is handed. Local rows come from the shared
library and the cached catalogue. The one outbound request is Wikidata's
allowlisted ``wbsearchentities`` prefix search, bounded here for the whole room.
"""
from __future__ import annotations

from collections import OrderedDict
import re
import threading
import time
from urllib.parse import urlencode

import catalogue_https
import portal_commands
import search_query

MIN_ONLINE = 3
MAX_QUERY = 100
LIMIT = 8
_LOCAL_SHARE = 5  # rows kept for local matches when Wikidata also has some
_CACHE_SIZE, _CACHE_SECONDS = 64, 600.0
_OPERATOR = re.compile(r"[\w-]+:\S")  # library filter syntax or a URL, never a title
_PRIVATE = re.compile(r"[/\\@]")  # a path, link or address: never sent
_FILM = re.compile(r"^(?:(?:18|19|20|21)\d{2}|upcoming)\b.*\bfilm\b(?! series)", re.IGNORECASE)
_SHOW = re.compile(r"\b(?:television|TV|web) series\b|\bminiseries\b", re.IGNORECASE)
_NOT_WORK = re.compile(r"\b(?:episode|character|season|porn\w*|erotic)\b", re.IGNORECASE)
_LIBRARY_KINDS = {"films": "film", "shows": "show", "artists": "artist",
                  "albums": "album", "songs": "song"}
_CACHED_KINDS = {"film": "film", "series": "show", "programme": "", "music": "song", "book": "book"}


def clean(text) -> str:
    if not isinstance(text, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:MAX_QUERY]


def _folded(value) -> str:
    return search_query.normalise(value) if isinstance(value, str) else ""


def _row(title, year, kind: str, source: str) -> dict:
    return {"title": " ".join(str(title).split())[:160],
            "year": year if type(year) is int and 1800 <= year <= 2199 else None,
            "kind": kind, "source": source}


def local_rows(query: str, page, cached) -> list[dict]:
    """Titles from a library result page and cached records that complete ``query``."""
    typed = _folded(query).split()

    def completes(title) -> bool:
        have = _folded(title).split()
        return bool(typed) and all(any(word.startswith(part) for word in have) for part in typed)

    rows = []
    for group in (page or {}).get("groups") or []:
        kind = _LIBRARY_KINDS.get(group.get("type"), "")
        for item in group.get("items") or []:
            title = item.get("title") or item.get("name")
            if completes(title):
                rows.append(_row(title, item.get("year"), kind, "library"))
    for record in cached or []:
        kind, title = record.get("kind"), record.get("title")
        if kind in _CACHED_KINDS and completes(title):
            rows.append(_row(title, record.get("year"), _CACHED_KINDS[kind], "catalogue"))
    start = " ".join(typed)
    rows.sort(key=lambda row: not _folded(row["title"]).startswith(start))  # stable
    return rows


def merge(local: list[dict], remote: list[dict]) -> list[dict]:
    """At most ``LIMIT`` rows, one per title and year, local first."""
    def key(row) -> str:  # "Robin Hood, Prince" and "Robin Hood - Prince" are one title
        return " ".join(re.findall(r"[^\W_]+", _folded(row["title"])))

    # #8924: cached catalogue years can be upload years; Wikidata's win.
    online = {key(row) for row in remote}
    local = [row for row in local if row["source"] != "catalogue" or key(row) not in online]
    share = _LOCAL_SHARE if remote else LIMIT
    seen: dict[str, set] = {}
    out = []
    for row in [*local[:share], *remote, *local[share:]]:
        name = key(row)
        years = seen.get(name)
        if not name or (years is not None and (row["source"] == "catalogue" or row["year"] is None
                                                or row["year"] in years or None in years)):
            continue
        seen.setdefault(name, set()).add(row["year"])
        out.append(row)
        if len(out) == LIMIT:
            break
    return out


def wikidata_url(query: str) -> str | None:
    """The allowlisted prefix-search URL, or None when nothing may be sent."""
    text = clean(query)
    if _OPERATOR.search(text) or _PRIVATE.search(text):
        return None
    text = " ".join(text.replace(":", " ").split())  # the endpoint refuses a colon
    if len(text) < MIN_ONLINE:
        return None
    url = "https://www.wikidata.org/w/api.php?" + urlencode({
        "action": "wbsearchentities", "format": "json", "search": text,
        "language": "en", "type": "item", "limit": "20"})
    catalogue_https.endpoint(url)
    return url


def wikidata_rows(data) -> list[dict]:
    """Films and series only: the prefix search also returns people, places and games."""
    found = data.get("search") if isinstance(data, dict) else None
    rows = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict):
            continue
        title, described = item.get("label"), item.get("description")
        if (not isinstance(title, str) or not title.isprintable()
                or not isinstance(described, str) or _NOT_WORK.search(described)):
            continue
        kind = "film" if _FILM.search(described) else "show" if _SHOW.search(described) else ""
        if kind:
            year = re.match(r"(\d{4})\b", described)
            rows.append(_row(title, int(year[1]) if year else None, kind, "wikidata"))
    return rows


class Lookups:
    """Room-wide bound on outbound suggestion lookups.

    At most two in flight and about two a second, a short reply cache, and a
    newer request from one session cancels that session's older one.
    """

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(2)
        self._rate = portal_commands.ParticipantRateLimiter(clock=clock, limits={"wikidata": (6.0, 2.0)})
        self._latest: OrderedDict[str, object] = OrderedDict()
        self._cache: OrderedDict[str, tuple[float, list]] = OrderedDict()

    def search(self, session: str, url: str, fetch_for) -> list[dict]:
        """``fetch_for(cancelled)`` returns the catalogue fetch; failures mean no rows."""
        ticket = object()
        with self._lock:
            self._latest[session] = ticket
            self._latest.move_to_end(session)
            while len(self._latest) > 64:
                self._latest.popitem(last=False)
            hit = self._cache.get(url)
            if hit and self._clock() < hit[0]:
                return list(hit[1])

        def cancelled() -> bool:
            with self._lock:
                return self._latest.get(session) is not ticket

        if not self._slots.acquire(timeout=0.5):  # a superseded read frees its slot quickly
            return []
        try:
            if cancelled() or self._rate.retry_after("room", "wikidata") > 0:
                return []
            data = fetch_for(cancelled)(url)
        except (OSError, ValueError, RecursionError):  # includes timeouts and LinkError
            return []
        finally:
            self._slots.release()
        if not isinstance(data, dict) or not isinstance(data.get("search"), list):
            return []
        rows = wikidata_rows(data)
        with self._lock:
            self._cache[url] = (self._clock() + _CACHE_SECONDS, rows)
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
        return list(rows)
