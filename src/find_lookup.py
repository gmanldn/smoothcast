"""Cache-backed ``lookup(name)`` for the Find classifier (#8070).

Answers "is this title a known show/film/album" from the reviewed metadata
cache only: one bounded read-only SQLite search, no network, no write. A miss,
a missing cache or any cache fault returns ``[]`` (unknown) and never raises.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import CancelledError, wait
from html import unescape
import re
import threading
import time

import external_identify
import task_runtime

LIMIT = 50
LIVE_LIMIT = 80
_FIND_KINDS = ("film", "show", "music", "book")


def _metadata_subject_terms(about, *, title="", creator="", maximum=2):
    """Bounded repeated proper-name hints from a matched book's description."""
    if not isinstance(about, str) or not about or type(maximum) is not int or not 1 <= maximum <= 3:
        return []
    plain = unescape(re.sub(r"<[^>]*>", " ", about))
    excluded = set(external_identify._normal(f"{title} {creator}").split())
    words = [word for word in re.findall(r"\b[A-Z][a-z]{3,}\b", plain)
             if word.casefold() not in excluded]
    counts = Counter(word.casefold() for word in words)
    display = {word.casefold(): word for word in words}
    ranked = sorted((word for word, count in counts.items() if count >= 2),
                    key=lambda word: (-counts[word], -len(word), word))
    return [display[word] for word in ranked[:maximum]]


class MetadataMatches(list):
    """List-compatible results plus request-local live coverage, not availability."""

    def __init__(self, rows=(), coverage=None):
        super().__init__(rows)
        self.coverage = {kind: (coverage or {}).get(kind, "not_searched")
                         for kind in _FIND_KINDS}


class CatalogueLookup:
    """One dynamic canonical database binding for Find reads and discoveries."""

    def __init__(self, get_path, factory=None):
        self._get_path, self._factory = get_path, factory
        self._path = self._cache = None
        self._lock = threading.Lock()

    def _bound_cache(self):
        path = self._get_path()
        if path is None:
            return None
        with self._lock:
            if self._cache is None or self._path != path:
                make = self._factory
                if make is None:
                    from external_metadata_cache import MetadataCache as make
                self._path, self._cache = path, make(path)
            return self._cache

    def __call__(self, name):
        try:
            if not isinstance(name, str) or not name.strip():
                return []
            cache = self._bound_cache()
            if cache is None:
                return []
            records = cache.search(name, limit=LIMIT)
            return [{key: r.get(key) for key in ("kind", "title", "year", "runtime", "artist", "author",
                                                      "provider", "provider_id", "imdb_id",
                                                      "season", "episode", "ambiguous")}
                    for r in records if isinstance(r, dict)]
        except Exception:  # noqa: BLE001 - a bad cache must only mean "unknown"
            return []

    def harvest(self, name, rows, stopped):
        """Persist a bounded number of direct public catalogue facts, never search aliases."""
        try:
            cache = self._bound_cache()
            if cache is None:
                return
            from external_metadata_cache import clean_record
            wanted = external_identify._normal(name)
            candidates = [row for row in rows[:LIVE_LIMIT] if isinstance(row, dict)]
            candidates.sort(key=lambda row: external_identify._normal(row.get("title")) != wanted)
            seen = set()
            for row in candidates:
                if stopped() or len(seen) >= 8:
                    return
                # Episodes may contain series fallback facts; books need a
                # dedicated schema. Do not claim either as qualified records.
                if row.get("kind") not in ("film", "series", "music") or row.get("ambiguous"):
                    continue
                if (row.get("provider"), row["kind"]) not in (
                        ("Apple", "film"), ("TVmaze", "series"), ("Apple", "music")):
                    continue
                if type(row.get("provider_id")) is not int:
                    continue
                record = clean_record({**row, "confidence": 0.93,
                                       "match_basis": "direct_provider_record"})
                if record is None or record["identity_id"] in seen:
                    continue
                seen.add(record["identity_id"])
                if not stopped():
                    cache.put_identity(record)
        except Exception:  # noqa: BLE001 - optional harvesting cannot break Find
            return


def cache_lookup(get_path, *, factory=None):
    """Return a callable bound to the current canonical cache path."""
    return CatalogueLookup(get_path, factory)


def for_external(external):
    """Lookup bound to a headless external model's duration/metadata cache path."""
    return cache_lookup(lambda: getattr(getattr(external, "duration_cache", None), "path", None))


_LIVE_SLOTS = threading.BoundedSemaphore(2)
LIVE_SECONDS = 10.0  # #8869: a misspelled title needs three rounds of film lookups
_KINDS = frozenset(("series", "episode", "programme", "film", "music", "book"))


def with_live_fallback(cached, live, cancelled, *, broad=False):
    """Exact classification uses cached identities first; broad Find also searches live.

    The live callback is metadata-only and uses a reviewed, bounded transport.
    Do not substitute a related torrent title for a work identity.
    """
    def lookup(name):
        if cancelled():
            return []
        rows = cached(name) if callable(cached) else []
        wanted = external_identify._normal(name)
        exact = [row for row in rows if isinstance(row, dict)
                 and isinstance(row.get("kind"), str) and row["kind"] in _KINDS
                 and external_identify._normal(row.get("title")) == wanted] if isinstance(rows, list) else []
        retained = rows[:LIMIT] if broad and isinstance(rows, list) else exact
        if cancelled():
            return []
        fallback = MetadataMatches(retained) if broad else retained
        if (exact and not broad) or not callable(live):
            return fallback
        if not _LIVE_SLOTS.acquire(blocking=False):
            return fallback
        unavailable = dict.fromkeys(_FIND_KINDS, "unavailable")
        try:
            deadline = time.monotonic() + LIVE_SECONDS

            def stopped():
                return cancelled() or time.monotonic() >= deadline

            found = live(name, stopped, deadline)
            if cancelled():
                return []
            if isinstance(found, list) and (not stopped() or isinstance(found, MetadataMatches)):
                harvest = getattr(cached, "harvest", None)
                if callable(harvest) and not stopped():
                    harvest(name, found, stopped)
                if cancelled():
                    return []
                return MetadataMatches([*found[:LIVE_LIMIT], *retained][:100],
                                       getattr(found, "coverage", None)) if broad else found
            return MetadataMatches(retained, unavailable) if broad else []
        except (OSError, ValueError, TypeError, KeyError, TimeoutError):
            return MetadataMatches(retained, unavailable) if broad and not cancelled() else []
        finally:
            _LIVE_SLOTS.release()
    return lookup


# Bound queued plus running work, including after a caller's deadline. A
# stalled DNS or provider must not create an unbounded backlog.
_KIND_SLOTS = {kind: threading.BoundedSemaphore(2) for kind in (*_FIND_KINDS, "film_exact", "film_tmdb")}


def _exact_film(name, fetch, cancelled):
    """Reuse the independently reviewed exact-entity resolver for Find only."""
    from wikimedia_duration import film_metadata

    parsed = external_identify.parse(name)
    if parsed is None or parsed[2] is not None or parsed[3] is not None or cancelled():
        return []
    title, year, _, _ = parsed
    row = film_metadata(title, year, lambda url: external_identify._get(fetch, url), cancelled)
    return [row] if row is not None and not cancelled() else []


def _merge_film_observations(primary, exact, *, prefer_exact=True):
    """Never substitute anonymous fallback facts for an identified edition."""
    rows, status = primary
    other, other_status = exact
    seen = {(external_identify._normal(row.get("title")), row.get("year"))
            for row in rows if isinstance(row, dict)}
    additions = [row for row in other if isinstance(row, dict)
                 and (external_identify._normal(row.get("title")), row.get("year")) not in seen]
    # Keep the independent exact observation within the bounded film budget,
    # even if a broad title query filled the entire primary result list.
    if prefer_exact:
        merged = [*additions, *rows][:20]
    else:
        # Neither broad catalogue may crowd the other out of the display budget.
        merged = rows[:max(10, 20 - len(additions))] + additions[:max(10, 20 - len(rows))]
    if other_status == "not_searched":
        return merged, status
    if status == "not_searched":
        return merged, "partial" if other_status in ("searched", "partial") else other_status
    if status == other_status == "searched":
        return merged, "searched"
    if status in ("searched", "partial") or other_status in ("searched", "partial"):
        return merged, "partial"
    return merged, "unavailable"


def _book_supports_show_alias(book, show, alias):
    """Require two reviewed catalogues to support the same book-series link."""
    if (not isinstance(book, dict) or not isinstance(show, dict)
            or book.get("kind") != "book" or book.get("provider") != "Apple"
            or show.get("kind") != "series" or show.get("provider") != "TVmaze"
            or book.get("query_match") is not True
            or not external_identify.canonical_identity(book)
            or not external_identify.canonical_identity(show)):
        return False
    about, summary = book.get("about"), show.get("description")
    author, title = book.get("author"), show.get("title")
    if not all(isinstance(value, str) and value for value in (about, summary, author, title, alias)):
        return False
    needle = external_identify._normal(alias)
    return (title.casefold() == alias.casefold() and needle in external_identify._normal(about)
            and needle in external_identify._normal(summary)
            and external_identify._normal(author) in external_identify._normal(summary))


def publish_early(lookup, classify, publish, enrich=None):
    """#8820: publish identified works while downloads are still being searched.

    ``classify(lookup, coverage)`` returns the works. The returned lookup answers
    each name once, so the final reply reuses this observation. ``finish`` waits
    for the early publication; nothing is published after it returns.
    ``enrich(works)`` runs after the first publication, which it never delays.
    """
    seen, once_lock, send_lock, closed = {}, threading.Lock(), threading.Lock(), [False]

    def once(name):
        with once_lock:
            if name not in seen:
                seen[name] = lookup(name)
            return seen[name]

    def work():
        coverage = {}

        def send(rows):
            with send_lock:
                if rows and not closed[0]:
                    publish({"works": rows, "metadata_coverage": coverage})

        works = classify(once, coverage)
        send(works)
        if enrich and works and not closed[0]:
            richer = enrich(works)
            if richer != works:
                send(richer)

    runtime = task_runtime.shared()
    # A dedicated runtime-owned thread, not a pool slot: classify() reaches
    # live_candidates(), which waits on the bounded "find_metadata" pool.
    thread = runtime.spawn_daemon("find-early-works", runtime.scope(), lambda _: work(),
                                  thread_name="find-early-works")

    def finish():
        if thread is not None:  # None: the runtime is already shutting down
            thread.join(LIVE_SECONDS + 1)
        with send_lock:
            closed[0] = True

    return once, finish


def live_candidates(name, fetch, cancelled, deadline, *, extra_films=None):
    """Fan out independent metadata lanes; only publish completed observations."""
    runtime = task_runtime.shared()
    scope = runtime.scope(deadline=max(0.0, deadline - time.monotonic()))
    futures = {}

    def submit(kind):
        slot = _KIND_SLOTS[kind]
        if cancelled() or scope.cancelled or not slot.acquire(blocking=False):
            return None

        def work(worker_scope):
            def stopped():
                return worker_scope.cancelled or cancelled()

            if stopped():
                return [], "not_searched"
            if kind == "film_tmdb":
                try:
                    found = extra_films(name, stopped, deadline)
                except Exception:  # noqa: BLE001 - an optional provider must not erase other results
                    found = None
                return (found, "searched") if isinstance(found, list) and not stopped() else ([], "unavailable")
            succeeded = failed = False

            def observed_fetch(url):
                nonlocal succeeded, failed
                if stopped():
                    failed = True
                    return None
                valid = False
                try:
                    result = fetch(url)
                    valid = external_identify.valid_catalogue(url, result)
                    return result if valid else None
                finally:
                    # The existing catalogue adapter catches provider failures.
                    # Record the failed attempt even when that adapter returns [].
                    succeeded = succeeded or valid
                    failed = failed or not valid

            if kind == "film_exact":
                found = _exact_film(name, observed_fetch, stopped)
            else:
                found = external_identify.find_title_candidates(name, kind, observed_fetch, stopped)
            if stopped():
                return [], "unavailable"
            status = ("partial" if failed else "searched") if succeeded else (
                "unavailable" if failed else "not_searched")
            return found, status

        future = None
        try:
            # A blocked storefront must not occupy the independent exact
            # identity slot. Both pools have bounded admission and the same
            # absolute request deadline.
            future = runtime.submit({"film_exact": "catalogue", "film_tmdb": "network"}.get(
                kind, "find_metadata"), scope, work)
            if future is not None:
                future.add_done_callback(lambda _: slot.release())
            return future
        finally:
            if future is None:
                slot.release()

    try:
        kinds = _FIND_KINDS if fetch is not None or extra_films is None else ()
        for kind in kinds:
            future = submit(kind)
            if future is not None:
                futures[kind] = future
        if callable(fetch):
            parsed = external_identify.parse(name)
            if parsed is not None and parsed[2] is None and parsed[3] is None:
                future = submit("film_exact")
                if future is not None:
                    futures["film_exact"] = future
        if callable(extra_films):
            future = submit("film_tmdb")
            if future is not None:
                futures["film_tmdb"] = future
        # Reserve a small return margin within the caller's absolute budget.
        done, _ = wait(futures.values(), timeout=max(0.0, deadline - time.monotonic() - 0.1))
        if cancelled():
            return []
        def observation(kind):
            future = futures.get(kind)
            if future is None:
                return [], "not_searched"
            if future not in done or future.cancelled():
                return [], "unavailable"
            outcome = future.result()
            if outcome is None:
                return [], "unavailable"
            found, status = outcome
            return (found if isinstance(found, list) else []), status

        found_by_kind = {}
        coverage = {}
        for kind in _FIND_KINDS:
            found, status = observation(kind)
            if kind == "film":
                found, status = _merge_film_observations((found, status), observation("film_exact"))
                found, status = _merge_film_observations((found, status), observation("film_tmdb"),
                                                        prefer_exact=False)
            coverage[kind] = status
            found_by_kind[kind] = found[:20]

        # A title search can name a novel whose series has a different title.
        # Use a repeated proper name from that matched book's public description
        # only as a hint; require the TV catalogue to confirm both the series
        # name and the same author before it enters the result set.
        aliases = []
        for book in found_by_kind.get("book", []):
            if book.get("query_match") is not True:
                continue
            aliases = _metadata_subject_terms(
                book.get("about"), title=book.get("title", ""), creator=book.get("author", ""), maximum=1)
            if aliases:
                break
        shows = found_by_kind.get("show", [])
        for alias in aliases:
            def related_work(worker_scope, alias=alias):
                def stopped():
                    return worker_scope.cancelled or cancelled()

                succeeded = failed = False

                def observed_fetch(url):
                    nonlocal succeeded, failed
                    if stopped():
                        failed = True
                        return None
                    valid = False
                    try:
                        result = fetch(url)
                        valid = external_identify.valid_catalogue(url, result)
                        return result if valid and not stopped() else None
                    finally:
                        succeeded = succeeded or valid
                        failed = failed or not valid

                related = external_identify.find_title_candidates(alias, "show", observed_fetch, stopped)
                if stopped():
                    return [], "unavailable"
                return related, ("partial" if failed else "searched") if succeeded else (
                    "unavailable" if failed else "not_searched")

            # Related-title enrichment shares the same bounded TV lane and absolute
            # deadline. It must never hold or erase already identified works.
            slot = _KIND_SLOTS["show"]
            outcome = None
            if not cancelled() and not scope.cancelled and slot.acquire(blocking=False):
                future = None
                try:
                    future = runtime.submit("find_metadata", scope, related_work)
                    if future is not None:
                        future.add_done_callback(lambda _, slot=slot: slot.release())
                        try:
                            outcome = future.result(timeout=max(0.0, deadline - time.monotonic() - 0.05))
                        except (TimeoutError, CancelledError):
                            pass
                finally:
                    if future is None:
                        slot.release()
            if cancelled():
                return []
            if outcome is None or scope.cancelled:
                related, status = [], "unavailable"
            else:
                related, status = outcome
            for show in related:
                if any(_book_supports_show_alias(book, show, alias)
                       for book in found_by_kind.get("book", [])):
                    show = {**show, "query_match": True}
                    shows.append(show)
            previous = coverage.get("show")
            if status != "searched" and previous == "searched":
                coverage["show"] = "partial"
            elif status in ("searched", "partial") and previous in ("unavailable", "not_searched"):
                coverage["show"] = "partial"
            elif status == "unavailable" and previous == "not_searched":
                coverage["show"] = "unavailable"
        found_by_kind["show"] = shows[:LIVE_LIMIT]
        rows = [row for kind in _FIND_KINDS for row in found_by_kind.get(kind, [])]
        return MetadataMatches(rows, coverage)
    finally:
        scope.cancel()
