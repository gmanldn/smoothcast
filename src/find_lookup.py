"""Cache-backed ``lookup(name)`` for the Find classifier (#8070).

Answers "is this title a known show/film/album" from the reviewed metadata
cache only: one bounded read-only SQLite search, no network, no write. A miss,
a missing cache or any cache fault returns ``[]`` (unknown) and never raises.
"""
from __future__ import annotations

import threading
import time

import external_identify

LIMIT = 50


def cache_lookup(get_path, *, factory=None):
    """``get_path()`` returns the cache file path or None; resolved at call time."""
    state = {"path": None, "cache": None}
    lock = threading.Lock()

    def lookup(name):
        try:
            path = get_path()
            if path is None or not isinstance(name, str) or not name.strip():
                return []
            with lock:
                if state["cache"] is None or state["path"] != path:
                    make = factory
                    if make is None:
                        from external_metadata_cache import MetadataCache as make
                    state["path"], state["cache"] = path, make(path)
                cache = state["cache"]
            records = cache.search(name, limit=LIMIT)
            return [{key: r.get(key) for key in ("kind", "title", "year", "runtime", "artist")}
                    for r in records if isinstance(r, dict)]
        except Exception:  # noqa: BLE001 - a bad cache must only mean "unknown"
            return []
    return lookup


def for_external(external):
    """Lookup bound to a headless external model's duration/metadata cache path."""
    return cache_lookup(lambda: getattr(getattr(external, "duration_cache", None), "path", None))


_LIVE_SLOTS = threading.BoundedSemaphore(2)
LIVE_SECONDS = 6.0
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
        if (exact and not broad) or not callable(live):
            return retained
        if not _LIVE_SLOTS.acquire(blocking=False):
            return retained
        try:
            deadline = time.monotonic() + LIVE_SECONDS

            def stopped():
                return cancelled() or time.monotonic() >= deadline

            found = live(name, stopped, deadline)
            if cancelled():
                return []
            if isinstance(found, list) and not stopped():
                return [*found[:LIMIT], *retained] if broad else found
            return retained if broad else []
        except (OSError, ValueError, TypeError, KeyError, TimeoutError):
            return retained if broad and not cancelled() else []
        finally:
            _LIVE_SLOTS.release()
    return lookup
