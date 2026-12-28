"""Backup and restore must work for folders whose names look like URI syntax (#5766)."""
import sqlite3

import pytest

from src.sqlite_backup import backup_database
from src.sqlite_backup_restore import _verify, restore_database

NAMES = ["p%20q", "100%25 done", "a#b", "q?x=1", "sp ace", "%41"]


def _make(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE t(x)")
    db.execute("INSERT INTO t VALUES(7)")
    db.commit()
    db.close()


@pytest.mark.parametrize("name", NAMES)
def test_backup_then_restore_in_uri_like_folder(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    live = folder / "lib.db"
    _make(live)
    made = backup_database(live, folder / "bak")
    assert made is not None
    live.write_bytes(b"not a database")
    assert restore_database(live, folder / "bak") == made
    assert sqlite3.connect(live).execute("SELECT x FROM t").fetchone() == (7,)


@pytest.mark.parametrize("name", NAMES)
def test_verify_reads_the_named_file(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    _make(folder / "ok.db")
    assert _verify(folder / "ok.db") is True


def test_verify_does_not_read_a_decoded_neighbour(tmp_path):
    (tmp_path / "A").mkdir()
    _make(tmp_path / "A" / "x.db")
    (tmp_path / "%41").mkdir()
    (tmp_path / "%41" / "x.db").write_bytes(b"not a database")
    assert _verify(tmp_path / "%41" / "x.db") is False
