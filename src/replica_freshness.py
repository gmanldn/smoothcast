"""Read-only, redacted replication freshness summary (#5767). No origin ids, names or paths.

Counts replica origins by state and reports only the age bucket of the oldest successful
sync, so a stuck mesh peer is visible without disclosing who it is. Anything that cannot be
read is reported as unknown (None / a non-"available" status), never as a false zero.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import stat

import store

STATES = ("fresh", "stale", "syncing", "failed", "offline")
AGE_BUCKETS = ((60, "lt_1m"), (900, "lt_15m"), (3600, "lt_1h"), (86400, "lt_1d"))
MAX_ORIGINS = 100_000


def _bucket(age: float) -> str:
    return next((name for limit, name in AGE_BUCKETS if age < limit), "ge_1d")


def freshness(path: Path, *, now: float) -> dict:
    result: dict = {"status": "unavailable", "origins": None, "states": None,
                    "never_synced": None, "failing": None, "oldest_sync_age": None}
    path = Path(path)
    try:
        try:
            info = path.lstat()
        except FileNotFoundError:
            result["status"] = "missing"
            return result
        if not stat.S_ISREG(info.st_mode):
            return result                                   # never follow a symlinked database
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True,
                                     timeout=0.05, isolation_level=None)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            rows = db.execute("SELECT state, last_synced_at, fail_count FROM origins LIMIT ?",
                              (MAX_ORIGINS,)).fetchall()
    except sqlite3.Error as exc:
        if store.is_sqlite_corruption(exc):
            result["status"] = "corrupt"
        return result
    except (OSError, ValueError):
        return result
    states: dict[str, int] = {}
    oldest: float | None = None
    for state, synced, fails in rows:
        key = state if state in STATES else "other"
        states[key] = states.get(key, 0) + 1
        if isinstance(synced, (int, float)) and 0 <= now - synced:
            oldest = max(oldest or 0.0, now - synced)
    result.update(status="available", origins=len(rows), states=states,
                  never_synced=sum(1 for r in rows if r[1] is None),
                  failing=sum(1 for r in rows if isinstance(r[2], int) and r[2] > 0),
                  oldest_sync_age=None if oldest is None else _bucket(oldest))
    return result
