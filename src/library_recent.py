"""Recently added media from the local library index (#9329). Pure SQL, bounded.

The index keeps each file's modification time, not the moment it was first seen, so that
is the ordering used: a file written into a shared folder (a download, a copy, a recording)
carries the time it arrived. A file copied with its old timestamp preserved sorts by that
older time and may fall outside the window.
"""
from __future__ import annotations

import math
import sqlite3

import search_engine

DAYS = 30
LIMIT = 12
MAX_LIMIT = 48
FUTURE_SLACK_S = 86400          # a clock a day ahead is tolerated; anything later is not "recent"
KINDS = ("video", "music")


def rows(conn: sqlite3.Connection, folder_ids: list[str], now: float,
         days: int = DAYS, limit: int = LIMIT) -> list[dict]:
    """Newest first: index rows from ``folder_ids`` changed in the last ``days`` days."""
    if not folder_ids or not isinstance(now, (int, float)) or not math.isfinite(now) or now <= 0:
        return []
    try:
        days = max(1, min(int(days), 365))
        limit = max(1, min(int(limit), MAX_LIMIT))
    except (TypeError, ValueError, OverflowError):
        days, limit = DAYS, LIMIT
    floor, ceiling = int((now - days * 86400) * 1e9), int((now + FUTURE_SLACK_S) * 1e9)
    folders = list(folder_ids)[:64]
    marks = ",".join("?" * len(folders))
    kinds = ",".join("?" * len(KINDS))
    found = conn.execute(
        f"SELECT {search_engine.SELECT}, e.mtime_ns FROM entries e WHERE e.folder_id IN ({marks})"
        f" AND e.kind IN ({kinds}) AND e.mtime_ns BETWEEN ? AND ?"
        " ORDER BY e.mtime_ns DESC, e.content_key LIMIT ?",
        [*folders, *KINDS, floor, ceiling, limit]).fetchall()
    out = []
    for values in found:
        row = dict(zip(search_engine.COLS, values[:-1]))
        row["added"] = int(values[-1] // 1_000_000_000)
        out.append(row)
    return out


def items(found: list[dict]) -> list[dict]:
    """Rows as room items: the search item shape plus ``added`` (Unix seconds)."""
    return [{**search_engine._item(row), "added": row["added"]} for row in found]
