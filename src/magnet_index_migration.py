"""Resumable, unpublished title-index backfill for retained public catalogues.

Call on a dedicated, idle SQLite connection from a maintenance worker. No
scheduling or network I/O here; caller supplies lock and progress budgets.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import closing

MAX_BATCH = 256
_PREFIX = "sc_title_stage"


def _exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _triggers(db, prefix, keys, index):
    # All identifiers are fixed internal literals, never caller input.
    db.execute(f"""CREATE TRIGGER {prefix}_insert AFTER INSERT ON observations BEGIN
        INSERT INTO {keys}(infohash, provider) VALUES (new.infohash, new.provider);
        INSERT INTO {index}(rowid, title) SELECT rowid, new.title FROM {keys}
        WHERE infohash=new.infohash AND provider=new.provider; END""")
    db.execute(f"""CREATE TRIGGER {prefix}_delete AFTER DELETE ON observations BEGIN
        DELETE FROM {index} WHERE rowid IN (SELECT rowid FROM {keys}
        WHERE infohash=old.infohash AND provider=old.provider);
        DELETE FROM {keys} WHERE infohash=old.infohash AND provider=old.provider; END""")
    db.execute(f"""CREATE TRIGGER {prefix}_update AFTER UPDATE ON observations
        WHEN old.title != new.title BEGIN UPDATE {index} SET title=new.title WHERE rowid IN
        (SELECT rowid FROM {keys} WHERE infohash=old.infohash AND provider=old.provider); END""")


def _drop_triggers(db):
    for suffix in ("insert", "delete", "update"):
        db.execute(f"DROP TRIGGER {_PREFIX}_{suffix}")


def _start(db):
    db.execute("""CREATE TABLE sc_title_stage_keys (
        rowid INTEGER PRIMARY KEY, infohash BLOB NOT NULL, provider TEXT NOT NULL,
        UNIQUE(infohash, provider))""")
    db.execute("CREATE VIRTUAL TABLE sc_title_stage_index USING fts5(title)")
    db.execute("CREATE TABLE sc_title_stage_cursor (infohash BLOB NOT NULL, provider TEXT NOT NULL)")
    db.execute("INSERT INTO sc_title_stage_cursor VALUES (?, ?)", (b"", ""))
    _triggers(db, _PREFIX, "sc_title_stage_keys", "sc_title_stage_index")


def _publish(db):
    _drop_triggers(db)
    db.execute("ALTER TABLE sc_title_stage_keys RENAME TO title_keys")
    db.execute("ALTER TABLE sc_title_stage_index RENAME TO title_index")
    _triggers(db, "title_index", "title_keys", "title_index")
    db.execute("DROP TABLE sc_title_stage_cursor")


def _discard(db):
    _drop_triggers(db)
    db.execute("DROP TABLE sc_title_stage_index")
    db.execute("DROP TABLE sc_title_stage_keys")
    db.execute("DROP TABLE sc_title_stage_cursor")


def advance(db: sqlite3.Connection, *, batch: int = MAX_BATCH) -> bool:
    """Advance one committed batch; True only when canonical index is ready.

    Existing readers ignore shadow tables. Older writers still fire staging
    triggers; an older atomic migration may win, in which case discard staging.
    Errors roll back the whole step. No transaction owned by the caller is used.
    """
    if type(batch) is not int or not 1 <= batch <= MAX_BATCH or db.in_transaction:
        raise ValueError("Require an idle connection and a bounded batch")
    with db:
        db.execute("BEGIN IMMEDIATE")
        staged = _exists(db, "sc_title_stage_cursor")
        if _exists(db, "title_index"):
            if staged:
                _discard(db)
            return True
        if not staged:
            _start(db)
        cursor = db.execute("SELECT infohash, provider FROM sc_title_stage_cursor").fetchone()
        rows = db.execute("""SELECT infohash, provider, title FROM observations
            WHERE (infohash, provider) > (?, ?) ORDER BY infohash, provider LIMIT ?""",
                          (*cursor, batch)).fetchall()
        for infohash, provider, title in rows:
            inserted = db.execute("INSERT OR IGNORE INTO sc_title_stage_keys(infohash, provider) VALUES (?, ?)",
                                  (infohash, provider))
            if inserted.rowcount:
                db.execute("INSERT INTO sc_title_stage_index(rowid, title) VALUES (?, ?)",
                           (inserted.lastrowid, title))
        if len(rows) < batch:
            _publish(db)
            return True
        db.execute("UPDATE sc_title_stage_cursor SET infohash=?, provider=?", tuple(rows[-1][:2]))
        return False


_SLICE_SLOT = threading.BoundedSemaphore(1)


def run_slice(connect, scope) -> bool:
    """Do at most eight committed pages on a dedicated maintenance connection."""
    if scope.cancelled:
        return False
    try:
        with closing(connect()) as db:
            db.set_progress_handler(lambda: int(scope.cancelled), 1000)
            for _ in range(8):
                if scope.cancelled:
                    return False
                if advance(db):
                    return True
    except (OSError, sqlite3.Error):
        return False  # advisory maintenance; durable cursor survives rollback
    return False


def schedule(connect, runtime) -> bool:
    """Admit at most one query-triggered slice; never wait for its completion."""
    if not _SLICE_SLOT.acquire(blocking=False):
        return False
    future = None
    try:
        future = runtime.submit("disk", runtime.scope(deadline=1.0),
                                lambda scope: run_slice(connect, scope))
        if future is None:
            return False
        future.add_done_callback(lambda _future: _SLICE_SLOT.release())
        return True
    except (OSError, RuntimeError):
        return False
    finally:
        if future is None:
            _SLICE_SLOT.release()
