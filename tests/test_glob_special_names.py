"""Names derived from user paths must match literally in prefix globs (#5757).

A configured database or cache folder such as ``lib[1].db`` contains glob
metacharacters. Sibling-file cleanup built as ``glob(name + ...)`` then matches
nothing, so retention, quarantine bounds and stale-temp cleanup silently stop.
"""
import sqlite3

import pytest

import hls_cache_migration as mig
import mesh_cache as mc
from src.sqlite_backup import backup_database, list_backups
from src.sqlite_backup_restore import restore_database

NAMES = ["lib[1]", "lib*", "lib?x", "lib[!a]"]


@pytest.mark.parametrize("stem", NAMES)
def test_backup_retention_and_restore_match_names_literally(tmp_path, stem):
    live = tmp_path / f"{stem}.db"
    db = sqlite3.connect(live)
    db.execute("CREATE TABLE t(x)")
    db.execute("INSERT INTO t VALUES(7)")
    db.commit()
    db.close()
    made = [backup_database(live, tmp_path / "bak", keep=2, wall=lambda i=i: 1000 + i)
            for i in range(4)]
    assert all(made)
    assert list_backups(live, tmp_path / "bak") == sorted(made[-2:])
    assert len(list((tmp_path / "bak").glob("*.bak"))) == 2
    live.write_bytes(b"not a database")
    assert restore_database(live, tmp_path / "bak") == made[-1]


@pytest.mark.parametrize("stem", NAMES)
def test_backup_list_ignores_a_pattern_sibling(tmp_path, stem):
    live = tmp_path / f"{stem}.db"
    live.write_bytes(b"")
    (tmp_path / "bak").mkdir()
    (tmp_path / "bak" / "libX.db.000000000001000.bak").write_bytes(b"x")
    assert list_backups(live, tmp_path / "bak") == []


@pytest.mark.parametrize("stem", ["c[1]", "c*"])
def test_mesh_cache_quarantine_is_bounded(tmp_path, stem):
    path = tmp_path / f"{stem}.sqlite"
    for stamp in range(5):
        (tmp_path / f"{stem}.sqlite.corrupt-{stamp}").write_bytes(b"x")
    path.write_bytes(b"garbage" * 50)
    mc.MeshCache(path).open().close()
    left = [p for p in tmp_path.iterdir() if ".corrupt-" in p.name]
    assert len(left) <= mc.MAX_QUARANTINED


@pytest.mark.parametrize("name", ["t[1]", "t*"])
def test_migration_removes_stale_temporaries_of_a_pattern_named_target(tmp_path, name):
    source, target = tmp_path / "legacy", tmp_path / name
    source.mkdir()
    (source / "movie.m3u8").write_text("#EXTM3U\n", encoding="utf-8")
    stale = tmp_path / f".{name}.migrate-old"
    stale.mkdir()
    (stale / "junk").write_bytes(b"x")
    assert mig.migrate(source, target)["status"] == "migrated"
    assert not stale.exists()


@pytest.mark.parametrize("stem", ["c[1]", "c*"])
def test_mesh_cache_forget_removes_quarantined_copies(tmp_path, stem):
    path = tmp_path / f"{stem}.sqlite"
    cache = mc.MeshCache(path).open()
    (tmp_path / f"{stem}.sqlite.corrupt-1").write_bytes(b"x")
    cache.forget()
    assert not [p for p in tmp_path.iterdir() if ".corrupt-" in p.name]
