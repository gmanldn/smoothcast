"""Maintenance must open the named database even when its folder looks like URI syntax."""
import sqlite3

import pytest

from src.sqlite_maintenance import maintain_database

NAMES = ["p%20q", "100%25 done", "a#b", "q?x=1", "sp ace", "%41", "café [1]"]


def _wal_db(path):
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE t(x)")
    db.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(50)])
    db.commit()
    return db


@pytest.mark.parametrize("name", NAMES)
def test_maintains_database_in_uri_like_folder(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    holder = _wal_db(folder / "lib.db")
    try:
        result = maintain_database(folder / "lib.db")
    finally:
        holder.close()
    assert result.get("deferred") is False, result
    assert result["optimized"] is True


def test_does_not_maintain_a_percent_decoded_neighbour(tmp_path):
    (tmp_path / "A").mkdir()
    neighbour = _wal_db(tmp_path / "A" / "lib.db")
    (tmp_path / "%41").mkdir()
    own = _wal_db(tmp_path / "%41" / "lib.db")
    try:
        before = (tmp_path / "A" / "lib.db-wal").stat().st_size
        result = maintain_database(tmp_path / "%41" / "lib.db")
        assert result.get("deferred") is False, result
        assert (tmp_path / "A" / "lib.db-wal").stat().st_size == before
        assert result["wal_pages"] > 0
    finally:
        neighbour.close()
        own.close()
