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


def _backups(tmp_path, src, n):
    clock = iter(range(1000, 1000 + n))
    return [backup_database(src, tmp_path / "bak", keep=n, wall=lambda: next(clock))
            for _ in range(n)]


def test_restore_replaces_a_damaged_database_with_the_newest_good_backup(tmp_path):
    from src.sqlite_backup import restore_database

    src = tmp_path / "a.db"
    _make(src, rows=3)
    _backups(tmp_path, src, 1)
    (tmp_path / "a.db-wal").write_bytes(b"uncheckpointed-wal")
    (tmp_path / "a.db-shm").write_bytes(b"shared-memory-state")
    src.write_bytes(b"not a database" * 100)
    restored = restore_database(src, tmp_path / "bak", wall=lambda: 1.0)
    assert restored is not None
    assert sqlite3.connect(src).execute("SELECT count(*) FROM t").fetchone()[0] == 3
    aside = list(tmp_path.glob("a.db.damaged-*"))
    assert len(aside) == 1 and aside[0].read_bytes().startswith(b"not a database")
    assert (tmp_path / "a.db-wal.damaged-1000").read_bytes() == b"uncheckpointed-wal"
    assert (tmp_path / "a.db-shm.damaged-1000").read_bytes() == b"shared-memory-state"


def test_restore_skips_a_corrupt_newest_backup(tmp_path):
    from src.sqlite_backup import restore_database

    src = tmp_path / "a.db"
    _make(src, rows=3)
    old, new = _backups(tmp_path, src, 2)
    new.write_bytes(b"garbage" * 500)
    src.write_bytes(b"x" * 10)
    restored = restore_database(src, tmp_path / "bak")
    assert restored == old
    assert sqlite3.connect(src).execute("SELECT count(*) FROM t").fetchone()[0] == 3


def test_restore_refuses_when_no_backup_verifies_and_leaves_the_database(tmp_path):
    from src.sqlite_backup import restore_database

    src = tmp_path / "a.db"
    _make(src)
    (only,) = _backups(tmp_path, src, 1)
    only.write_bytes(b"garbage" * 500)
    before = src.read_bytes()
    assert restore_database(src, tmp_path / "bak") is None
    assert src.read_bytes() == before
    assert not list(tmp_path.glob("a.db.damaged-*"))


def test_missing_source_is_not_created_and_leaves_no_partial(tmp_path):
    src = tmp_path / "gone.db"
    assert backup_database(src, tmp_path / "bak") is None
    assert not src.exists()
    assert list_backups(src, tmp_path / "bak") == []
    assert not list((tmp_path / "bak").glob("*.partial"))


def test_keep_below_one_still_retains_the_newest_backup(tmp_path):
    src = tmp_path / "a.db"
    _make(src)
    clock = iter(range(1000, 1010))
    made = [backup_database(src, tmp_path / "bak", keep=0, wall=lambda: next(clock))
            for _ in range(3)]
    assert list_backups(src, tmp_path / "bak") == made[-1:]
