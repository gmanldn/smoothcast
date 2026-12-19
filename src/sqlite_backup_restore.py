"""Verified recovery of an authoritative SQLite database backup (#6329)."""
from __future__ import annotations

import glob
import shutil
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

from store import promote_file, quarantine

SUFFIX = ".bak"


def _verify(path: Path) -> bool:
    try:
        db = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True)
        try:
            return db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            db.close()
    except sqlite3.Error:
        return False


def list_backups(source: Path, backup_dir: Path) -> list[Path]:
    """Published backups of ``source``, oldest first."""
    return sorted(Path(backup_dir).glob(f"{glob.escape(Path(source).name)}.*{SUFFIX}"))


def restore_database(target: Path | str, backup_dir: Path | str, *,
                     wall: Callable[[], float] = time.time) -> Path | None:
    """Restore ``target`` from the newest backup that verifies; return it.

    Backups are tried newest first and each is re-verified just before use. The
    current database and its ``-wal``/``-shm`` sidecars are moved aside, never
    deleted. Returns None without changing anything if no backup verifies.
    """
    target, backup_dir = Path(target), Path(backup_dir)
    for candidate in reversed(list_backups(target, backup_dir)):
        if not _verify(candidate):
            continue
        staged = target.with_name(target.name + ".restoring")
        try:
            shutil.copyfile(candidate, staged)
            if not _verify(staged):
                raise sqlite3.DatabaseError("staged restore failed integrity check")
            stamp = int(wall() * 1000)
            for suffix in ("", "-wal", "-shm"):
                live = target.with_name(target.name + suffix)
                if live.exists() and not quarantine(live, f".damaged-{stamp}"):
                    raise OSError(f"could not set {live.name} aside")
            promote_file(staged, target, mode=0o600)
        except (sqlite3.Error, OSError):
            staged.unlink(missing_ok=True)
            continue
        return candidate
    return None
