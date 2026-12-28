"""Playback-deferred database upkeep for a background worker (#5766).

``housekeep`` is the one caller of ``maintain_database`` and ``backup_database``.
It runs on the worker's own thread (never an event loop), does nothing while
``busy()`` reports playback pressure, and takes a verified backup only when the
newest one is older than ``interval`` seconds, so a restart never re-backs-up.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from sqlite_backup import backup_database, list_backups
from sqlite_maintenance import maintain_database

BACKUP_INTERVAL = 24 * 3600.0   # seconds between verified backups of one database
BACKUP_KEEP = 3                 # verified backups retained per database
BACKUP_DIR_NAME = "backups"     # sibling directory of each database


def default_targets() -> list[Path]:
    """Stable singleton databases worth backing up beside the library index.

    ``install_store`` and ``replica_store`` have one fixed path each. The media
    catalogue is per upload root (no single path), so it is not covered here.
    """
    import install_store
    import replica_store
    return [install_store.database_path(), Path(replica_store.DEFAULT_DB)]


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
              interval: float = BACKUP_INTERVAL, keep: int = BACKUP_KEEP) -> dict[str, Any]:
    """Maintain ``db`` and back it up when due; report what happened."""
    db, backup_dir = Path(db), Path(backup_dir)
    if busy() or not db.is_file():
        return {"deferred": True}
    result: dict[str, Any] = {"deferred": False, "maintenance": maintain_database(db, busy=busy)}
    newest = _newest_stamp(db, backup_dir)
    if newest is None or wall() - newest >= interval:
        result["backup"] = backup_database(db, backup_dir, keep=keep, busy=busy, wall=wall)
    return result


def housekeep_many(dbs: Sequence[Path | str], *, busy: Callable[[], bool] = lambda: False,
                   wall: Callable[[], float] = time.time,
                   interval: float = BACKUP_INTERVAL, keep: int = BACKUP_KEEP) -> dict[str, dict[str, Any]]:
    """Run ``housekeep`` per database (backups in ``<db dir>/backups``); one failure never blocks the rest."""
    out: dict[str, dict[str, Any]] = {}
    for db in map(Path, dbs):
        if busy():
            out[str(db)] = {"deferred": True}
            continue
        try:
            out[str(db)] = housekeep(db, db.parent / BACKUP_DIR_NAME, busy=busy, wall=wall,
                                     interval=interval, keep=keep)
        except Exception as exc:  # noqa: BLE001 - upkeep is best effort
            out[str(db)] = {"error": type(exc).__name__}
    return out
