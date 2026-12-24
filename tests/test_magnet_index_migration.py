"""Real SQLite: bounded, restartable shadow index and atomic visibility."""
import sqlite3
from contextlib import closing

import pytest

from magnet_index_migration import MAX_BATCH, advance


def _create(path, count=7):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE observations (infohash BLOB NOT NULL, provider TEXT NOT NULL,
                   title TEXT NOT NULL, PRIMARY KEY (infohash, provider)) WITHOUT ROWID""")
        db.executemany("INSERT INTO observations VALUES (?, 'archive', ?)",
                       ((bytes([i]) * 20, f"Open film {i}") for i in range(1, count + 1)))


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


def _assert_complete(db):
    assert _table(db, "title_index") and not _table(db, "sc_title_stage_cursor")
    assert db.execute("""SELECT o.infohash, o.provider, o.title FROM observations o
        ORDER BY o.infohash, o.provider""").fetchall() == db.execute("""SELECT k.infohash, k.provider, f.title
        FROM title_keys k JOIN title_index f ON k.rowid=f.rowid ORDER BY k.infohash,k.provider""").fetchall()
    assert db.execute("SELECT count(*) FROM title_index").fetchone() == db.execute(
        "SELECT count(*) FROM observations").fetchone()


def test_bounded_restart_and_atomic_visibility(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    _create(path)
    for expected in (2, 4, 6):
        with closing(sqlite3.connect(path)) as db:
            assert not advance(db, batch=2)
            assert not _table(db, "title_index")
            assert db.execute("SELECT count(*) FROM sc_title_stage_keys").fetchone() == (expected,)
    with closing(sqlite3.connect(path)) as db:
        assert advance(db, batch=2)
        _assert_complete(db)
        assert advance(db, batch=2)
        with db:
            db.execute("UPDATE observations SET title='New documentary' WHERE infohash=?", (bytes([1])*20,))
            db.execute("DELETE FROM observations WHERE infohash=?", (bytes([2])*20,))
            db.execute("INSERT INTO observations VALUES (?, 'webtorrent', 'Another open film')", (b'z'*20,))
        _assert_complete(db)
        assert db.execute("SELECT count(*) FROM title_index WHERE title_index MATCH 'documentary'").fetchone() == (1,)


def test_legacy_writer_changes_on_both_sides_of_cursor(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    _create(path)
    with closing(sqlite3.connect(path)) as db:
        assert not advance(db, batch=3)
    with closing(sqlite3.connect(path)) as old, old:
        old.execute("INSERT INTO observations VALUES (?, 'archive', 'Before cursor')", (b'\0'*20,))
        old.execute("INSERT INTO observations VALUES (?, 'archive', 'After cursor')", (b'z'*20,))
        old.execute("UPDATE observations SET title='Updated prefix' WHERE infohash=?", (bytes([1])*20,))
        old.execute("UPDATE observations SET title='Updated suffix' WHERE infohash=?", (bytes([7])*20,))
        old.execute("DELETE FROM observations WHERE infohash=?", (bytes([2])*20,))
        old.execute("DELETE FROM observations WHERE infohash=?", (bytes([5])*20,))
    with closing(sqlite3.connect(path)) as db:
        for _ in range(10):
            if advance(db, batch=2):
                break
        else:
            pytest.fail("migration did not finish within the fixture budget")
        _assert_complete(db)


def test_rollback_keeps_cursor_and_staged_rows_atomic(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    _create(path)
    with closing(sqlite3.connect(path)) as db:
        assert not advance(db, batch=2)
        before = db.execute("SELECT * FROM sc_title_stage_cursor").fetchone()
        with db:
            db.execute("""CREATE TRIGGER abort_cursor BEFORE UPDATE ON sc_title_stage_cursor
                       BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="fixture interruption"):
            advance(db, batch=2)
        assert db.execute("SELECT * FROM sc_title_stage_cursor").fetchone() == before
        assert db.execute("SELECT count(*) FROM sc_title_stage_keys").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM sc_title_stage_index").fetchone() == (2,)
        assert not _table(db, "title_index")
        with db:
            db.execute("DROP TRIGGER abort_cursor")
    with closing(sqlite3.connect(path)) as db:
        for _ in range(10):
            if advance(db, batch=2):
                break
        else:
            pytest.fail("migration did not finish within the fixture budget")
        _assert_complete(db)


def test_existing_canonical_index_wins_over_staging(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    _create(path)
    with closing(sqlite3.connect(path)) as db:
        assert not advance(db, batch=2)
        with db:
            db.execute("CREATE TABLE title_keys (rowid INTEGER PRIMARY KEY, infohash BLOB, provider TEXT)")
            db.execute("CREATE VIRTUAL TABLE title_index USING fts5(title)")
            db.execute("INSERT INTO title_keys(infohash,provider) SELECT infohash,provider FROM observations")
            db.execute("""INSERT INTO title_index(rowid,title) SELECT k.rowid,o.title FROM title_keys k
                       JOIN observations o ON k.infohash=o.infohash AND k.provider=o.provider""")
        assert advance(db, batch=2)
        _assert_complete(db)
        assert not _table(db, "sc_title_stage_index")
        assert not _table(db, "sc_title_stage_keys")


@pytest.mark.parametrize("bad", [0, -1, MAX_BATCH+1, True, 2.0])
def test_invalid_batch_leaves_no_staging(tmp_path, bad):
    path = tmp_path / "catalogue.sqlite"
    _create(path)
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(ValueError):
            advance(db, batch=bad)
        assert not _table(db, "sc_title_stage_cursor")


def test_active_transaction_remains_owned_by_caller(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    _create(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN")
        with pytest.raises(ValueError):
            advance(db)
        assert db.in_transaction
        db.rollback()
        assert not _table(db, "sc_title_stage_cursor")
