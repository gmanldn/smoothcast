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
        else:
            ok = _norm(row.get("title")) == _norm(name) and row.get("year") == a
        value = row.get("duration")
        if (ok and type(value) in (int, float) and math.isfinite(value)
                and 0 < value <= 24 * 3600):
            found.add(float(value))
    return found.pop() if len(found) == 1 else None
