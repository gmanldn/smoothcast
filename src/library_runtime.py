"""Exact local-library runtime match for an external film/episode identity."""
from __future__ import annotations

import math
import re


def _norm(value: object) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", str(value or "")).casefold().split())


def library_duration_from_rows(query: tuple, rows: list) -> float | None:
    """Exact local-library runtime for a film/episode identity, else None.

    Ambiguity (several rows with different runtimes) and implausible values
    are rejected rather than guessed. Pure; the caller supplies bounded rows.
    """
    if not (isinstance(query, tuple) and len(query) == 4 and isinstance(rows, list)):
        return None
    kind, name, a, b = query
    found: set[float] = set()
    for row in rows[:200]:
        if not isinstance(row, dict) or row.get("kind") != "video":
            continue
        if kind == "episode":
            ok = (_norm(row.get("show")) == _norm(name) and row.get("season") == a
                  and row.get("episode") == b)
        elif kind == "film":
            ok = _norm(row.get("title")) == _norm(name) and row.get("year") == a
        else:
            continue  # programme-only identity needs independent catalogue evidence
        value = row.get("duration")
        if (ok and type(value) in (int, float) and math.isfinite(value)
                and 0 < value <= 24 * 3600):
            found.add(float(value))
    return found.pop() if len(found) == 1 else None


class LibraryDurationProvider:
    """Adds a local-library stage to an existing duration provider (or None).

    ``library_duration`` is blocking SQLite work: call it only from the
    observation's background worker, never the GTK/main thread.
    """

    def __init__(self, base, indexer_getter):
        self.base = base
        self._indexer = indexer_getter

    def __getattr__(self, name):
        if name in {"youtube_duration", "title_duration"} and self.base is not None:
            return getattr(self.base, name)
        raise AttributeError(name)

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
        return None if cancelled() else library_duration_from_rows(query, rows)
