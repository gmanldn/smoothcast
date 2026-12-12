"""Online SQLite backup with integrity check and bounded retention (#5766).

A backup is an authoritative point-in-time copy, distinct from rebuilding a
disposable cache. It uses SQLite's online backup API so writers are never
blocked for long, verifies the copy before publishing it, and keeps only the
newest ``keep`` verified snapshots.
"""
from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

from store import promote_file

SUFFIX = ".bak"


def _verify(path: Path) -> bool:
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            db.close()
    except sqlite3.Error:
        return False


def list_backups(source: Path, backup_dir: Path) -> list[Path]:
    """Published backups of ``source``, oldest first."""
    return sorted(Path(backup_dir).glob(f"{Path(source).name}.*{SUFFIX}"))


def backup_database(source: Path | str, backup_dir: Path | str, *, keep: int = 3,
                    busy: Callable[[], bool] | None = None,
                    wall: Callable[[], float] = time.time) -> Path | None:
    """Copy ``source`` online into ``backup_dir``; return the new backup path.

    Returns None without touching anything when ``busy()`` reports playback
    pressure, or when the copy fails verification (the partial file is removed
    and existing backups are kept). Retention prunes only after success.
    """
    source, backup_dir = Path(source), Path(backup_dir)
    if busy is not None and busy():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = int(wall() * 1000)
    final = backup_dir / f"{source.name}.{stamp:015d}{SUFFIX}"
    partial = final.with_name(final.name + ".partial")
    try:
        src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=5.0)
        try:
            dst = sqlite3.connect(partial)
            try:
                src.backup(dst, pages=256, sleep=0.01)
            finally:
                dst.close()
        finally:
            src.close()
        if not _verify(partial):
            raise sqlite3.DatabaseError("backup failed integrity check")
        promote_file(partial, final, mode=0o600)
    except (sqlite3.Error, OSError):
        partial.unlink(missing_ok=True)
        return None
    for stale in list_backups(source, backup_dir)[:-max(1, keep)]:
        stale.unlink(missing_ok=True)
    return final

from sqlite_backup_restore import restore_database as restore_database  # noqa: E402
