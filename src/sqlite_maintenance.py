"""Controlled SQLite maintenance that never competes with playback (#5766).

A passive WAL checkpoint plus ``PRAGMA optimize`` on one database. It skips
entirely under playback pressure, never creates a missing database, uses the
short interactive busy budget so a writer is not held up, and reports a lock
as a deferral instead of raising.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import sqlite_busy


def maintain_database(path: Path | str, *,
                      busy: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Checkpoint (passive) and optimize ``path``; return what happened."""
    path = Path(path)
    if (busy is not None and busy()) or not path.is_file():
        return {"deferred": True}
    try:
        db = sqlite_busy.connect_bounded(path.absolute().as_uri() + "?mode=rw", "interactive", uri=True)
    except sqlite3.Error as exc:
        return {"deferred": True, "error": str(exc)}
    try:
        blocked, wal_pages, done = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        db.execute("PRAGMA optimize")
    except sqlite3.Error as exc:
        return {"deferred": True, "error": str(exc)}
    finally:
        db.close()
    return {"deferred": False, "optimized": True, "checkpoint_busy": blocked,
            "wal_pages": wal_pages, "checkpointed_pages": done}
