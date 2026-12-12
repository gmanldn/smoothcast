"""Housekeeping is the product caller of maintenance and backup (#5766)."""
import sqlite3
from pathlib import Path

import library_index_v2
import sqlite_housekeeping as hk
from sqlite_backup import list_backups



def _db(path):
    c = sqlite3.connect(path)
    c.execute("create table t(x)")
    c.execute("insert into t values (1)")
    c.commit()
    c.close()
    return path


def test_busy_defers_everything(tmp_path):
    db = _db(tmp_path / "a.db")
    assert hk.housekeep(db, tmp_path / "bak", busy=lambda: True) == {"deferred": True}
    assert not (tmp_path / "bak").exists()


def test_backup_taken_then_skipped_until_interval(tmp_path):
    db = _db(tmp_path / "a.db")
    bak = tmp_path / "bak"
    first = hk.housekeep(db, bak, wall=lambda: 1000.0)
    assert first["maintenance"]["optimized"] and first["backup"] is not None
    again = hk.housekeep(db, bak, wall=lambda: 1000.0 + 60)
    assert "backup" not in again
    later = hk.housekeep(db, bak, wall=lambda: 1000.0 + hk.BACKUP_INTERVAL + 1)
    assert later["backup"] is not None
    assert len(list_backups(db, bak)) == 2


def test_missing_db_defers(tmp_path):
    assert hk.housekeep(tmp_path / "no.db", tmp_path / "bak")["deferred"] is True


def test_indexer_housekeep_passes_busy_and_swallows_errors(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(hk, "housekeep", lambda *a, **k: calls.append((a, k)))
    ix = library_index_v2.LibraryIndexer(tmp_path / "ix.db", busy=lambda: True)
    ix.housekeep()
    (db, bak), kw = calls[0]
    assert Path(db) == tmp_path / "ix.db" and Path(bak) == tmp_path / "backups"
    assert kw["busy"]() is True
    monkeypatch.setattr(hk, "housekeep", lambda *a, **k: 1 / 0)
    ix.housekeep()
    ix._conn.close()


def test_indexer_housekeep_writes_verified_backup(tmp_path):
    ix = library_index_v2.LibraryIndexer(tmp_path / "ix.db", clock=lambda: 5000.0)
    ix.housekeep()
    ix._conn.close()
    assert len(list_backups(tmp_path / "ix.db", tmp_path / "backups")) == 1
