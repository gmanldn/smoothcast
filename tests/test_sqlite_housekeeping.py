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


def test_many_backs_up_each_db_once_per_interval_and_isolates_failures(tmp_path):
    (tmp_path / "d1").mkdir()
    a = _db(tmp_path / "d1" / "a.db")
    b = _db(tmp_path / "b.db")
    out = hk.housekeep_many([a, b, tmp_path / "missing.db"], wall=lambda: 1000.0)
    assert out[str(a)]["backup"] is not None and out[str(b)]["backup"] is not None
    assert out[str(tmp_path / "missing.db")] == {"deferred": True}
    assert len(list_backups(a, a.parent / hk.BACKUP_DIR_NAME)) == 1
    soon = hk.housekeep_many([a, b], wall=lambda: 1000.0 + 60)
    assert all("backup" not in r for r in soon.values())
    due = hk.housekeep_many([a, b], wall=lambda: 1000.0 + hk.BACKUP_INTERVAL + 1)
    assert all(r["backup"] is not None for r in due.values())


def test_many_defers_under_busy_and_survives_errors(tmp_path, monkeypatch):
    a = _db(tmp_path / "a.db")
    assert hk.housekeep_many([a], busy=lambda: True) == {str(a): {"deferred": True}}
    monkeypatch.setattr(hk, "housekeep", lambda *x, **k: 1 / 0)
    assert hk.housekeep_many([a]) == {str(a): {"error": "ZeroDivisionError"}}


def test_indexer_upkeeps_extra_databases_with_fake_clock(tmp_path):
    (tmp_path / "o").mkdir()
    other = _db(tmp_path / "o" / "x.db")
    ix = library_index_v2.LibraryIndexer(tmp_path / "ix.db", clock=lambda: 5000.0)
    ix.extra_databases = [other]
    ix.housekeep()
    ix._conn.close()
    assert len(list_backups(other, other.parent / "backups")) == 1


def test_default_targets_are_install_and_replica_stores():
    import install_store
    import replica_store
    assert hk.default_targets() == [install_store.database_path(), Path(replica_store.DEFAULT_DB)]


def test_indexer_housekeep_failure_is_logged_with_a_code_not_silent(tmp_path, monkeypatch):
    import error_log
    lines = []
    monkeypatch.setattr(error_log, "_THROTTLE", {})
    monkeypatch.setattr(error_log, "log", lambda message, **kw: lines.append((message, kw.get("code"))))
    monkeypatch.setattr(hk, "housekeep", lambda *a, **k: 1 / 0)
    ix = library_index_v2.LibraryIndexer(tmp_path / "ix.db")
    ix.housekeep()
    ix.housekeep()  # throttled: a failing worker must not flood the log
    ix._conn.close()
    assert len(lines) == 1 and lines[0][1] == "runtime.background_job_failed"
