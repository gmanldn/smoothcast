import sqlite3

from src.sqlite_maintenance import maintain_database


def _wal_db(path, rows=50):
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE t(x)")
    db.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(rows)])
    db.commit()
    return db


def test_pressure_defers_without_opening_the_database(tmp_path):
    path = tmp_path / "a.db"
    _wal_db(path).close()
    assert maintain_database(tmp_path / "missing.db", busy=lambda: True) == {"deferred": True}
    assert maintain_database(path, busy=lambda: True) == {"deferred": True}


def test_idle_maintenance_checkpoints_the_wal(tmp_path):
    path = tmp_path / "a.db"
    keeper = _wal_db(path)
    wal = tmp_path / "a.db-wal"
    assert wal.stat().st_size > 0
    result = maintain_database(path)
    keeper.close()
    assert result["deferred"] is False and result["optimized"] is True
    assert result["checkpoint_busy"] == 0
    assert result["wal_pages"] >= 1 and result["checkpointed_pages"] == result["wal_pages"]


def test_a_concurrent_writer_is_never_blocked_or_raised_against(tmp_path):
    path = tmp_path / "a.db"
    writer = _wal_db(path)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO t VALUES(999)")
    result = maintain_database(path)
    assert result["deferred"] is False
    assert result["checkpoint_busy"] == 0
    assert result["wal_pages"] >= 1 and result["checkpointed_pages"] >= 1
    writer.commit()
    assert writer.execute("SELECT count(*) FROM t").fetchone()[0] == 51
    writer.close()


def test_a_locked_database_reports_instead_of_raising(tmp_path):
    path = tmp_path / "a.db"
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE t(x)")
    db.execute("BEGIN EXCLUSIVE")
    try:
        result = maintain_database(path)
    finally:
        db.execute("ROLLBACK")
        db.close()
    assert result["deferred"] is True and "error" in result


def test_missing_database_is_not_created(tmp_path):
    result = maintain_database(tmp_path / "nope.db")
    assert result["deferred"] is True
    assert not (tmp_path / "nope.db").exists()


def test_backup_and_retention_work_beside_an_open_writer(tmp_path):
    from src.sqlite_backup import backup_database, list_backups

    path = tmp_path / "a.db"
    writer = _wal_db(path)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO t VALUES(999)")
    clock = iter(range(1000, 1010))
    made = [backup_database(path, tmp_path / "bak", keep=2, wall=lambda: next(clock))
            for _ in range(4)]
    writer.commit()
    writer.close()
    assert all(m is not None for m in made)
    assert list_backups(path, tmp_path / "bak") == made[-2:]
    copy = sqlite3.connect(made[-1])
    assert copy.execute("SELECT count(*) FROM t").fetchone()[0] == 50
    copy.close()
