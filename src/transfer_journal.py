"""Durable committed-offset journal for resumable transfers (#5763).

The transfer session contract keeps durable offsets in memory only. This
journal records exactly the offsets the caller confirms durable (never received
bytes), so a crash can resume at the last committed byte. Completion is
refused unless every byte is committed and the content hash matches.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import sqlite_busy

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS transfers("
    "tid TEXT PRIMARY KEY, owner TEXT NOT NULL, size INTEGER NOT NULL, "
    "digest TEXT, meta TEXT, committed INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0)"
)


class TransferJournal:
    def __init__(self, path: Path | str) -> None:
        self._lock = threading.Lock()
        self._db = sqlite_busy.connect_bounded(str(path), "background", check_same_thread=False)
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.execute(_SCHEMA)
            self._db.commit()
        except BaseException:  # noqa: BLE001 - close the database then re-raise
            self._db.close()
            raise

    def begin(self, tid: str, *, owner: str, size: int, digest: str | None,
              meta: str | None = None) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO transfers(tid, owner, size, digest, meta) "
                             "VALUES(?,?,?,?,?)", (tid, owner, int(size), digest, meta))

    def commit(self, tid: str, offset: int) -> bool:
        """Record ``offset`` as durable; false means there is no active journal row."""
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE transfers SET committed=MAX(committed, MIN(?, size)) "
                "WHERE tid=? AND done=0", (int(offset), tid))
            return cursor.rowcount == 1

    def complete(self, tid: str, computed_digest: str | None) -> bool:
        with self._lock, self._db:
            row = self._db.execute("SELECT size, digest, committed, done FROM transfers "
                                   "WHERE tid=?", (tid,)).fetchone()
            if row is None:
                return False
            size, digest, committed, done = row
            if done:
                return True
            if committed != size or (digest and computed_digest != digest):
                return False
            self._db.execute("UPDATE transfers SET done=1 WHERE tid=?", (tid,))
            return True

    def forget(self, tid: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM transfers WHERE tid=?", (tid,))

    def restore(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT tid, owner, size, digest, committed, done, meta FROM transfers").fetchall()
        return {tid: {"owner": owner, "size": size, "digest": digest,
                      "committed": committed, "done": bool(done), "meta": meta}
                for tid, owner, size, digest, committed, done, meta in rows}
