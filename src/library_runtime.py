"""Background runtime provider combining local index and optional catalogue."""
from __future__ import annotations

from library_runtime_match import _norm as _norm, library_duration_from_rows as library_duration_from_rows

class LibraryDurationProvider:
    """Adds a local-library stage to an existing duration provider (or None).

    ``library_duration`` is blocking SQLite work: call it only from the
    observation's background worker, never the GTK/main thread.
    """

    def __init__(self, base, indexer_getter):
        self.base = base
        self._indexer = indexer_getter

    def __getattr__(self, name):
        if name == "youtube_duration" and self.base is not None:
            return getattr(self.base, name)
        raise AttributeError(name)

    def title_duration(self, query, cancelled) -> float | None:
        lookup = getattr(self.base, "title_duration", None)
        if callable(lookup):
            return lookup(query, cancelled)
        from link_acquisition import catalogue_title_duration
        return catalogue_title_duration(query, cancelled)

    def library_duration(self, query, cancelled) -> float | None:
        indexer = self._indexer()
        search = getattr(indexer, "search_rows", None)
        if (not callable(search) or cancelled() or not isinstance(query, tuple)
                or len(query) != 4 or not isinstance(query[1], str) or not query[1]):
            return None
        try:
            rows = search(query[1], 50)
        except Exception:  # noqa: BLE001 - a closing/corrupt index must not break playback UI
            return None
        if cancelled() or (query[0] == "programme" and isinstance(rows, list) and len(rows) >= 50):
            return None  # a truncated search may conceal a second release
        return library_duration_from_rows(query, rows)
