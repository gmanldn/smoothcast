"""SQLite store for peers' replicated shared libraries (issue #411).

One read-only replica per origin, written only by ``replica_manager``. Every
page is applied in a single transaction so a crash never leaves half a page.
"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

import paths
import search_engine
import sqlite_busy
from sqlite_observe import metrics as db_metrics
from store import is_sqlite_corruption

MAX_ORIGINS = 16
MAX_ENTRIES_PER_ORIGIN = 200_000
MAX_DB_BYTES = 150 * 1024 * 1024
FIELDS = ("content_key", "kind", "title", "sort_title", "year", "show", "season", "episode",
          "artist", "album_artist", "album", "disc", "track", "genre", "duration",
          "width", "height", "langs", "size", "folder_label", "rel_path")
DEFAULT_DB = paths.legacy_cache_dir() / "replicas.sqlite3"


class ReplicaCapacityError(ValueError):
    """A peer catalogue exceeded its bounded per-origin row capacity."""

# Avoid REPLACE's delete/insert and two FTS index updates on identical replay.
# Compare every stored field (including non-searchable location facts) with
# NULL-safe SQLite equality; the existing primary key bounds the comparison.
_PUT_SQL = (
    f"INSERT OR REPLACE INTO rentries(origin_id,{','.join(FIELDS)}) "
    f"SELECT {','.join('?' * (len(FIELDS) + 1))} "
    "WHERE NOT EXISTS (SELECT 1 FROM rentries WHERE origin_id=? AND content_key=? AND "
    + " AND ".join(f"{field} IS ?" for field in FIELDS[1:]) + ")"
)

_COLS = ", ".join(search_engine._TEXT)
_VIEW = ", ".join(f"{search_engine._fold(c)} AS {c}" for c in search_engine._TEXT)


def _values(row: str) -> str:
    return ",".join(search_engine._fold(f"{row}.{c}") for c in search_engine._TEXT)


# Pre-folding replicas indexed raw text; drop that index so SCHEMA recreates it folded.
_UNFOLD = ("DROP TRIGGER IF EXISTS rentries_ai; DROP TRIGGER IF EXISTS rentries_ad;"
           "DROP TABLE IF EXISTS rentries_fts; DROP TABLE IF EXISTS rentries_tri;")
_REBUILD = ("INSERT INTO rentries_fts(rentries_fts) VALUES('rebuild');"
            "INSERT INTO rentries_tri(rentries_tri) VALUES('rebuild');")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS origins (
    origin_id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', epoch TEXT, seq INTEGER NOT NULL DEFAULT 0,
    entry_count INTEGER NOT NULL DEFAULT 0, last_synced_at REAL, last_seen_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'stale', snapshot_epoch TEXT, snapshot_cursor TEXT,
    snapshot_at_seq INTEGER, snapshot_active INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0, backoff_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS rentries (
    origin_id TEXT NOT NULL, {', '.join(f + (' INTEGER' if f in ('year','season','episode','disc','track','width','height','size') else ' REAL' if f == 'duration' else ' TEXT') for f in FIELDS)},
    PRIMARY KEY (origin_id, content_key));
CREATE INDEX IF NOT EXISTS rentries_kind_year ON rentries(kind, year, sort_title);
CREATE INDEX IF NOT EXISTS rentries_browse ON rentries(origin_id, folder_label, rel_path);
PRAGMA recursive_triggers=ON;
CREATE VIEW IF NOT EXISTS rentries_fold AS
  SELECT rowid AS id, {_VIEW}, {search_engine._fold('sort_title')} AS sort_title FROM rentries;
CREATE VIRTUAL TABLE IF NOT EXISTS rentries_fts USING fts5(
    {_COLS}, content='rentries_fold', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS rentries_tri USING fts5(
    sort_title, content='rentries_fold', content_rowid='id', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS rentries_ai AFTER INSERT ON rentries BEGIN
  INSERT INTO rentries_fts(rowid,{_COLS}) VALUES(new.rowid,{_values('new')});
  INSERT INTO rentries_tri(rowid,sort_title) VALUES(new.rowid,{search_engine._fold('new.sort_title')});
END;
CREATE TRIGGER IF NOT EXISTS rentries_ad AFTER DELETE ON rentries BEGIN
  INSERT INTO rentries_fts(rentries_fts,rowid,{_COLS}) VALUES('delete',old.rowid,{_values('old')});
  INSERT INTO rentries_tri(rentries_tri,rowid,sort_title)
    VALUES('delete',old.rowid,{search_engine._fold('old.sort_title')});
END;
"""


def _text(value: Any) -> Any:
    """Peers send JSON text that may hold lone surrogates; sqlite cannot bind those.

    Valid text is stored unchanged. Text with lone surrogates gets a U+FDD0
    marker, doubled backslashes and each surrogate as ``\\uXXXX``, so distinct
    peer strings stay distinct instead of all collapsing to ``?``.
    """
    if isinstance(value, str):
        try:
            value.encode("utf-8")
            return value
        except UnicodeEncodeError:
            return "\ufdd0" + "".join(
                f"\\u{ord(c):04x}" if 0xD800 <= ord(c) <= 0xDFFF
                else "\\\\" if c == "\\" else c for c in value)
    return value


class ReplicaStore:
    def __init__(self, path: Path = DEFAULT_DB, *, clock=time.time) -> None:
        self.path = Path(path)
        self.clock = clock
        self.recovered = False
        # One owner lock for every operation on the shared connection.
        self.lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.conn = self._open()

    def _open(self) -> sqlite3.Connection:
        conn = None
        failed_check = False
        try:
            conn = self._connect()
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                failed_check = True
                raise sqlite3.DatabaseError("quick_check failed")
            return conn
        except sqlite3.DatabaseError as exc:
            if conn is not None:
                conn.close()
            # A replica is rebuildable, but contention, missing FTS support,
            # disk-full and permission failures are not corruption evidence.
            if not failed_check and not is_sqlite_corruption(exc):
                raise
            if self.path.exists():
                self.path.rename(self.path.with_name(
                    f"{self.path.name}.corrupt-{int(self.clock())}"))
            self.recovered = True
            return self._connect()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite_busy.connect_bounded(self.path, "background", check_same_thread=False)
        if os.name == "posix":
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        try:
            # executescript does not wrap DDL in a transaction by itself.
            # Close on failure rolls back the entire schema change, not just its tail.
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name='rentries_fts'").fetchone()
            stale = row is not None and "rentries_fold" not in row[0]
            conn.executescript("BEGIN;\n" + (_UNFOLD if stale else "") + SCHEMA
                               + (_REBUILD if stale or row is None else "") + "\nCOMMIT;")
        except BaseException:  # noqa: BLE001 - close the local handle before quarantine, then re-raise
            conn.close()
            raise
        return conn

    # -- origins ----------------------------------------------------------
    def origin(self, origin_id: str) -> dict | None:
        with self.lock:
            cur = self.conn.execute("SELECT * FROM origins WHERE origin_id=?", (origin_id,))
            row = cur.fetchone()
            return dict(zip([c[0] for c in cur.description], row)) if row else None

    def origins(self) -> list[dict]:
        with self.lock:
            cur = self.conn.execute("SELECT * FROM origins ORDER BY name, origin_id")
            names = [c[0] for c in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]

    def touch_origin(self, origin_id: str, name: str, now: float) -> None:
        with self.lock, self.conn:
            if self.origin(origin_id) is None:
                if len(self.origins()) >= MAX_ORIGINS:
                    oldest = self.conn.execute(
                        "SELECT origin_id FROM origins ORDER BY last_seen_at LIMIT 1").fetchone()
                    if oldest:
                        self.conn.execute("DELETE FROM rentries WHERE origin_id=?", (oldest[0],))
                        self.conn.execute("DELETE FROM origins WHERE origin_id=?", (oldest[0],))
                self.conn.execute("INSERT INTO origins(origin_id,name,last_seen_at) VALUES(?,?,?)",
                                  (origin_id, _text(name)[:80], now))
            else:
                self.conn.execute("UPDATE origins SET name=?, last_seen_at=? WHERE origin_id=?",
                                  (_text(name)[:80] or "", now, origin_id))

    def set_state(self, origin_id: str, state: str) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE origins SET state=? WHERE origin_id=?", (state, origin_id))

    def record_failure(self, origin_id: str, now: float) -> float:
        with self.lock, self.conn:
            row = self.origin(origin_id)
            fails = (row["fail_count"] if row else 0) + 1
            wait = min(3600.0, 60.0 * 2 ** (fails - 1))
            self.conn.execute("UPDATE origins SET fail_count=?, backoff_until=? WHERE origin_id=?",
                              (fails, now + wait, origin_id))
            return wait

    def clear_backoff(self, origin_id: str) -> None:
        with self.lock, self.conn:
            self.conn.execute("UPDATE origins SET fail_count=0, backoff_until=0 WHERE origin_id=?",
                              (origin_id,))

    def delete_origin(self, origin_id: str) -> None:
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM rentries WHERE origin_id=?", (origin_id,))
            self.conn.execute("DELETE FROM origins WHERE origin_id=?", (origin_id,))

    def reset_origin(self, origin_id: str) -> None:
        """Drop an origin's rows but keep its record (stale epoch, bad data)."""
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM rentries WHERE origin_id=?", (origin_id,))
            self.conn.execute(
                "UPDATE origins SET epoch=NULL, seq=0, entry_count=0, snapshot_active=0, "
                "snapshot_cursor=NULL, snapshot_epoch=NULL, snapshot_at_seq=NULL WHERE origin_id=?",
                (origin_id,))

    # -- applying pages ---------------------------------------------------
    def _count(self, origin_id: str) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM rentries WHERE origin_id=?", (origin_id,)).fetchone()[0])

    def _put(self, origin_id: str, entry: dict) -> None:
        values = [origin_id, *(_text(entry.get(f)) for f in FIELDS)]
        self.conn.execute(_PUT_SQL, values + values)

    def _put_if_room(self, origin_id: str, entry: dict, count: int) -> int:
        """Return the new transaction-local count; existing entries can update at capacity."""
        key = _text(entry.get("content_key"))
        exists = self.conn.execute(
            "SELECT 1 FROM rentries WHERE origin_id=? AND content_key=? LIMIT 1",
            (origin_id, key)).fetchone()
        if exists is None and count >= MAX_ENTRIES_PER_ORIGIN:
            raise ReplicaCapacityError("peer catalogue exceeds the local row limit")
        self._put(origin_id, entry)
        return count + int(exists is None)

    def apply_snapshot_page(self, origin_id: str, epoch: str, entries: list[dict],
                            cursor: str | None, at_seq: int, now: float) -> None:
        """Apply one snapshot page atomically; ``cursor`` None marks the end."""
        with db_metrics.operation("replica_snapshot", self.lock):
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                row = self.origin(origin_id) or {}
                if row.get("snapshot_active") and row.get("snapshot_epoch") != epoch:
                    self.conn.execute("DELETE FROM rentries WHERE origin_id=?", (origin_id,))
                count = self._count(origin_id)
                for entry in entries:
                    count = self._put_if_room(origin_id, entry, count)
                if cursor is None:
                    self.conn.execute(
                        "UPDATE origins SET epoch=?, seq=?, snapshot_active=0, snapshot_cursor=NULL, "
                        "snapshot_epoch=NULL, snapshot_at_seq=NULL, last_synced_at=?, fail_count=0, "
                        "backoff_until=0, entry_count=?, "
                        "state='fresh' WHERE origin_id=?", (epoch, at_seq, now, count, origin_id))
                else:
                    self.conn.execute(
                        "UPDATE origins SET snapshot_active=1, snapshot_epoch=?, snapshot_cursor=?, "
                        "snapshot_at_seq=? WHERE origin_id=?", (epoch, cursor, at_seq, origin_id))
                self.conn.commit()
            except BaseException:  # noqa: BLE001 - roll back then re-raise
                self.conn.rollback()
                raise

    def apply_changes(self, origin_id: str, epoch: str, changes: list[dict], to_seq: int,
                      now: float) -> None:
        with db_metrics.operation("replica_changes", self.lock):
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                count = self._count(origin_id)
                for change in changes:
                    if change["op"] == "upsert":
                        count = self._put_if_room(origin_id, change["entry"], count)
                    else:
                        count -= self.conn.execute(
                            "DELETE FROM rentries WHERE origin_id=? AND content_key=?",
                            (origin_id, _text(change["content_key"]))).rowcount
                self.conn.execute(
                    "UPDATE origins SET epoch=?, seq=?, last_synced_at=?, fail_count=0, backoff_until=0, "
                    "entry_count=?, state='fresh' "
                    "WHERE origin_id=?", (epoch, to_seq, now, count, origin_id))
                self.conn.commit()
            except BaseException:  # noqa: BLE001 - roll back then re-raise
                self.conn.rollback()
                raise

    def keys(self, origin_id: str) -> set[str]:
        with self.lock:
            return {r[0] for r in self.conn.execute(
                "SELECT content_key FROM rentries WHERE origin_id=?", (origin_id,))}

    def db_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def evict_least_recently_seen(self) -> str | None:
        with self.lock:
            row = self.conn.execute("SELECT origin_id FROM origins ORDER BY last_seen_at LIMIT 1").fetchone()
            if row:
                self.delete_origin(row[0])
                return str(row[0])
            return None

    def close(self) -> None:
        with self.lock:
            self.conn.close()
