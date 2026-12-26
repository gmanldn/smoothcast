"""Transactional per-install tracker cache; legacy JSON remains available for rollback."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from store import Store


class TrackerStore(Store):
    """Store's existing cross-process admission plus a transactional SQLite snapshot.

    Each top-level record is independent. Unchanged records are not rewritten.
    The legacy JSON is read only until the first successful SQLite transaction.
    """

    def __init__(self, path: Path, legacy: Path | None = None):
        super().__init__(path)
        self.legacy = legacy

    def read(self, default=None):
        # Store.read skips nonexistent paths; preserve legacy state on first read.
        if not self.path.exists() and self.legacy is not None:
            return Store(self.legacy).read(default)
        return super().read(default)

    def _read_locked(self, fallback):
        if not self.path.exists():
            return Store(self.legacy).read(fallback) if self.legacy is not None else fallback
        try:
            with closing(sqlite3.connect(self.path, timeout=2)) as db:
                version, = db.execute("PRAGMA user_version").fetchone()
                if version != 1:
                    # A failed first transaction can leave an empty SQLite file.
                    # Do not overwrite a nonempty foreign schema.
                    if version == 0 and not db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                        return Store(self.legacy).read(fallback) if self.legacy is not None else fallback
                    raise OSError("Unsupported tracker cache schema")
                return {key: json.loads(value) for key, value in
                        db.execute("SELECT key, value FROM tracker_state")}
        except (sqlite3.Error, ValueError) as exc:
            raise OSError("Unreadable tracker cache") from exc

    def _write_locked(self, data, *, raise_errors=False):
        try:
            # The stable sidecar lock is held by Store.write/update. Create
            # owner-only files before SQLite opens them; transactions are durable.
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
            with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                version, = db.execute("PRAGMA user_version").fetchone()
                if version == 0:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                        raise OSError("Unsupported tracker cache schema")
                    db.execute("CREATE TABLE tracker_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                    db.execute("PRAGMA user_version=1")
                elif version != 1:
                    raise OSError("Unsupported tracker cache schema")
                existing = dict(db.execute("SELECT key, value FROM tracker_state"))
                db.executemany("DELETE FROM tracker_state WHERE key=?", [(key,) for key in existing.keys() - data.keys()])
                changed = [(key, value) for key, item in data.items()
                           if (value := json.dumps(item, sort_keys=True, separators=(",", ":"))) != existing.get(key)]
                db.executemany("INSERT INTO tracker_state VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               changed)
            self.last_error = None
            return True
        except sqlite3.Error as exc:
            raise OSError("Tracker cache transaction failed") from exc
