"""Playback-deferred database upkeep for a background worker (#5766).

``housekeep`` is the one caller of ``maintain_database`` and ``backup_database``.
It runs on the worker's own thread (never an event loop), does nothing while
``busy()`` reports playback pressure, and takes a verified backup only when the
newest one is older than ``interval`` seconds, so a restart never re-backs-up.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlite_backup import backup_database, list_backups
from sqlite_maintenance import maintain_database

BACKUP_INTERVAL = 24 * 3600.0


def _newest_stamp(db: Path, backup_dir: Path) -> float | None:
    for path in reversed(list_backups(db, backup_dir)):
        try:
            return int(path.name.rsplit(".", 2)[-2]) / 1000.0
        except ValueError:
            continue
    return None


def housekeep(db: Path | str, backup_dir: Path | str, *,
              busy: Callable[[], bool] = lambda: False,
              wall: Callable[[], float] = time.time,
              interval: float = BACKUP_INTERVAL, keep: int = 3) -> dict[str, Any]:
    """Maintain ``db`` and back it up when due; report what happened."""
    db, backup_dir = Path(db), Path(backup_dir)
    if busy() or not db.is_file():
        return {"deferred": True}
    result: dict[str, Any] = {"deferred": False, "maintenance": maintain_database(db, busy=busy)}
    newest = _newest_stamp(db, backup_dir)
    if newest is None or wall() - newest >= interval:
        result["backup"] = backup_database(db, backup_dir, keep=keep, busy=busy, wall=wall)
    return result
