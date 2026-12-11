import sqlite3

from src.sqlite_backup import backup_database, list_backups


def _make(path, rows=3):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE t(x)")
    db.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(rows)])
    db.commit()
    db.close()


def test_backup_is_consistent_copy(tmp_path):
    src = tmp_path / "a.db"
    _make(src)
    out = backup_database(src, tmp_path / "bak")
    assert out is not None and out.exists()
    assert sqlite3.connect(out).execute("SELECT count(*) FROM t").fetchone()[0] == 3


def test_busy_defers_without_writing(tmp_path):
    src = tmp_path / "a.db"
    _make(src)
    assert backup_database(src, tmp_path / "bak", busy=lambda: True) is None
    assert not (tmp_path / "bak").exists()


def test_retention_keeps_newest(tmp_path):
    src = tmp_path / "a.db"
    _make(src)
    clock = iter(range(1000, 1010))
    made = [backup_database(src, tmp_path / "bak", keep=2, wall=lambda: next(clock))
            for _ in range(4)]
    assert list_backups(src, tmp_path / "bak") == made[-2:]


def test_corrupt_source_keeps_old_backups(tmp_path):
    src = tmp_path / "a.db"
    _make(src)
    good = backup_database(src, tmp_path / "bak", wall=lambda: 1.0)
    src.write_bytes(b"not a database" * 100)
    assert backup_database(src, tmp_path / "bak", wall=lambda: 2.0) is None
    assert list_backups(src, tmp_path / "bak") == [good]
    assert not list((tmp_path / "bak").glob("*.partial"))
