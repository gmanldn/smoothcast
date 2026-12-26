"""Find search completion (#8909): local titles first, then Wikidata film names.

Pure apart from the ``fetch`` it is handed. Local rows come from the shared
library and the cached catalogue. The outbound requests are Wikidata's
allowlisted ``wbsearchentities`` prefix search, bounded here for the whole room.
That search mixes every kind of entity, so when it names few films a film-only
prefix search, most-linked first, fills in (#8927).
"""
from __future__ import annotations

from collections import OrderedDict
import re
import threading
import time
from urllib.parse import urlencode

import catalogue_https
import find_film_wikidata
import portal_commands
import search_query

MIN_ONLINE = 3
ENOUGH_ONLINE = 3  # fewer films and series than this asks the film-only search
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


def _completes(typed: list[str], title) -> bool:
    have = _folded(title).split()
    return bool(typed) and all(any(word.startswith(part) for word in have) for part in typed)


def local_rows(query: str, page, cached) -> list[dict]:
    """Titles from a library result page and cached records that complete ``query``."""
    typed = _folded(query).split()

    rows = []
    for group in (page or {}).get("groups") or []:
        kind = _LIBRARY_KINDS.get(group.get("type"), "")
        for item in group.get("items") or []:
            title = item.get("title") or item.get("name")
            if _completes(typed, title):
                rows.append(_row(title, item.get("year"), kind, "library"))
    for record in cached or []:
        kind, title = record.get("kind"), record.get("title")
        if kind in _CACHED_KINDS and _completes(typed, title):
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


def film_prefix_urls(query: str) -> tuple[str, ...]:
    """The film-only prefix search in English and "all languages" labels."""
    words = re.findall(r"[^\W_]+", clean(query).casefold())
    if wikidata_url(query) is None or not words or len(" ".join(words)) > 200:  # casefold grows (#9338)
        return ()
    search = f"{' '.join(words)}* haswbstatement:P31=Q11424"
    urls = tuple(find_film_wikidata._query_url(search, language) + "&gsrsort=incoming_links_desc"
                 for language in ("en", "mul"))
    for url in urls:
        catalogue_https.endpoint(url)
    return urls


def film_prefix_rows(query: str, pages: dict) -> list[dict]:
    """Film rows in the search's own order (non-numbers last) that complete ``query``."""
    typed = _folded(query).split()
    found = []
    for page in sorted(pages.values(), key=lambda p: i if type(i := p.get("index")) is int else float("inf")):
        terms = page["entityterms"]
        found.append({field: (terms.get(field) or [None])[0] for field in ("label", "description")})
    return [row for row in wikidata_rows({"search": found}) if _completes(typed, row["title"])]


class Lookups:
    """Room-wide bound on outbound suggestion lookups.

    At most two main and two film-only requests in flight (their own slots, so a slow
    fill-in never starves a main lookup, #9346), about two main reads and one film-only read a second,
    a short reply cache, and a newer request from one session cancels that
    session's older one.
    """

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._main_slots = threading.BoundedSemaphore(2)
        self._slots = threading.BoundedSemaphore(2)  # the film-only pair's
        self._rate = portal_commands.ParticipantRateLimiter(clock=clock, limits={
            "wikidata": (6.0, 2.0),
            "films": (4.0, 1.0),  # the fill-in never spends the main search's budget (#9297)
        })
        self._latest: OrderedDict[str, object] = OrderedDict()
        self._cache: OrderedDict[str, tuple[float, list]] = OrderedDict()

    def search(self, session: str, url: str, fetch_for, query: str = "") -> list[dict]:
        """``fetch_for(cancelled)`` returns the catalogue fetch; failures mean no rows.

        With ``query``, a reply naming few films is filled from the film-only search,
        under the same ticket so a newer request still cancels both.
        """
        ticket = object()
        with self._lock:
            self._latest[session] = ticket
            self._latest.move_to_end(session)
            while len(self._latest) > 64:
                self._latest.popitem(last=False)

        def cancelled() -> bool:
            with self._lock:
                return self._latest.get(session) is not ticket

        def mixed(fetch):
            data = fetch(url)
            if not isinstance(data, dict) or not isinstance(data.get("search"), list):
                return None
            return wikidata_rows(data)

        rows = self._read(url, fetch_for, cancelled, mixed)
        if rows is None:
            return []
        urls = film_prefix_urls(query) if len(rows) < ENOUGH_ONLINE else ()
        if not urls:
            return rows

        def films(fetch):
            def one(film_url):
                try:
                    reply = fetch(film_url)
                    return reply if catalogue_https.shareable_response(film_url, reply) else None
                except (OSError, ValueError, RecursionError):
                    return None

            replies = find_film_wikidata._both(lambda: one(urls[0]), lambda: one(urls[1]))
            if any(reply is None for reply in replies):  # never cache half an answer
                return None
            pages = find_film_wikidata._merge_pages(*map(find_film_wikidata._pages, replies))
            return film_prefix_rows(query, pages)

        return rows + (self._read(urls[0], fetch_for, cancelled, films,
                                  cost=len(urls), budget="films") or [])

    def _read(self, key: str, fetch_for, cancelled, read, cost: int = 1,
              budget: str = "wikidata") -> list[dict] | None:
        """One cached, bounded read; None when nothing could be read."""
        with self._lock:
            hit = self._cache.get(key)
            if hit and self._clock() < hit[0]:
                return list(hit[1])
        self._rate.wait("room", budget, cost, cancelled, self._sleep)  # outside the slot
        slots = self._slots if budget == "films" else self._main_slots
        held = sum(slots.acquire(timeout=0.5) for _ in range(cost))  # one per request in flight
        try:
            if held < cost or cancelled() or self._rate.retry_after("room", budget, cost) > 0:
                return None
            rows = read(fetch_for(cancelled))
        except (OSError, ValueError, RecursionError):  # includes timeouts and LinkError
            return None
        finally:
            for _ in range(held):
                slots.release()
        if rows is None:
            return None
        with self._lock:
            self._cache[key] = (self._clock() + _CACHE_SECONDS, rows)
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
        return list(rows)
