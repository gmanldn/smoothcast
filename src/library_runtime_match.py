"""Exact local-library runtime match for an external film/episode identity."""
from __future__ import annotations

import math
import re
from typing import Any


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
    years: set[int] = set()
    if kind == "programme" and (not _norm(name) or len(rows) >= 200):
        return None
    for row in rows[:200]:
        if not isinstance(row, dict) or row.get("kind") != "video":
            continue
        if kind == "episode":
            ok = (_norm(row.get("show")) == _norm(name) and row.get("season") == a
                  and row.get("episode") == b)
        elif kind == "film":
            ok = _norm(row.get("title")) == _norm(name) and row.get("year") == a
        elif kind == "programme":
            ok = (_norm(row.get("title")) == _norm(name) and not row.get("show")
                  and row.get("season") is None and row.get("episode") is None)
            if ok:
                year = row.get("year")
                if type(year) is not int or not 1920 <= year <= 2049:
                    return None  # an unidentified edition cannot disambiguate a bare title
                years.add(year)
        else:
            continue
        value: Any = row.get("duration")
        if (ok and type(value) in (int, float) and 0 < value <= 24 * 3600
                and math.isfinite(value)):
            found.add(float(value))
    if kind == "programme" and len(years) != 1:
        return None
    return found.pop() if len(found) == 1 else None
