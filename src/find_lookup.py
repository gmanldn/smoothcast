"""Cache-backed ``lookup(name)`` for the Find classifier (#8070).

Answers "is this title a known show/film/album" from the reviewed metadata
cache only: one bounded read-only SQLite search, no network, no write. A miss,
a missing cache or any cache fault returns ``[]`` (unknown) and never raises.
"""
from __future__ import annotations

import threading

LIMIT = 8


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
            return [{"kind": r.get("kind"), "title": r.get("title")}
                    for r in records if isinstance(r, dict)]
        except Exception:  # noqa: BLE001 - a bad cache must only mean "unknown"
            return []
    return lookup


def for_external(external):
    """Lookup bound to a headless external model's duration/metadata cache path."""
    return cache_lookup(lambda: getattr(getattr(external, "duration_cache", None), "path", None))
