"""Cache-backed ``lookup(name)`` for the Find classifier (#8070).

Answers "is this title a known show/film/album" from the reviewed metadata
cache only: one bounded read-only SQLite search, no network, no write. A miss,
a missing cache or any cache fault returns ``[]`` (unknown) and never raises.
"""
from __future__ import annotations

from concurrent.futures import wait
import threading
import time

import external_identify
import task_runtime

LIMIT = 50
LIVE_LIMIT = 80
_FIND_KINDS = ("film", "show", "music", "book")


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
            if isinstance(found, list) and not stopped():
                harvest = getattr(cached, "harvest", None)
                if callable(harvest):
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
_KIND_SLOTS = {kind: threading.BoundedSemaphore(2) for kind in _FIND_KINDS}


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


def live_candidates(name, fetch, cancelled, deadline):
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

            found = external_identify.find_title_candidates(name, kind, observed_fetch, stopped)
            if stopped():
                return [], "unavailable"
            status = ("partial" if failed else "searched") if succeeded else (
                "unavailable" if failed else "not_searched")
            return found, status

        future = None
        try:
            future = runtime.submit("find_metadata", scope, work)
            if future is not None:
                future.add_done_callback(lambda _: slot.release())
            return future
        finally:
            if future is None:
                slot.release()

    try:
        for kind in _FIND_KINDS:
            future = submit(kind)
            if future is not None:
                futures[kind] = future
        # Reserve a small return margin within the caller's absolute budget.
        done, _ = wait(futures.values(), timeout=max(0.0, deadline - time.monotonic() - 0.1))
        if cancelled():
            return []
        rows = []
        coverage = {}
        for kind in _FIND_KINDS:
            future = futures.get(kind)
            if future is None:
                continue
            if future not in done or future.cancelled():
                coverage[kind] = "unavailable"
                continue
            outcome = future.result()
            if outcome is None:
                coverage[kind] = "unavailable"
                continue
            found, coverage[kind] = outcome
            if isinstance(found, list):
                rows.extend(found[:20])
        return MetadataMatches(rows, coverage)
    finally:
        scope.cancel()
