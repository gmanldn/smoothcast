"""Keep the initial title index cheap without bulk migration on ingestion."""
import sqlite3
from contextlib import closing

from magnet_catalogue import Catalogue


def _row(n=1, title="Open film"):
    return {"id": f"{n:040x}", "title": title, "size": 42,
            "license": "https://creativecommons.org/licenses/by/4.0/"}


def _index_exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='title_index'").fetchone() is not None


def test_first_ingestion_creates_index_before_any_search(tmp_path):
    now = [100]
    cat = Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: now[0])
    assert cat.observe("archive", [_row(), _row(2)]) == 2
    with closing(sqlite3.connect(cat.path)) as db:
        assert _index_exists(db)
        assert db.execute("SELECT count(*) FROM title_index").fetchone() == (2,)
    now[0] = 101
    assert cat.observe("archive", [_row(title="New documentary")]) == 1
    with closing(sqlite3.connect(cat.path)) as db, db:
        assert db.execute("SELECT count(*) FROM title_index WHERE title_index MATCH 'documentary'").fetchone() == (1,)
        db.execute("DELETE FROM observations WHERE infohash=?", (bytes.fromhex(_row()["id"]),))
        assert db.execute("SELECT count(*) FROM title_index").fetchone() == (1,)


def test_legacy_nonempty_store_does_not_bulk_index_during_ingestion(tmp_path):
    cat = Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: 100)
    with closing(cat._connect()) as db, db:
        db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (b"a" * 20, "archive", "Legacy film", _row()["license"], 42, 100, 100))
    assert cat.observe("archive", [_row()]) == 1
    with closing(sqlite3.connect(cat.path)) as db:
        assert not _index_exists(db)
        assert db.execute("SELECT count(*) FROM observations").fetchone() == (2,)


def test_empty_only_guard_rechecks_under_write_lock(tmp_path):
    cat = Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: 100)
    with closing(cat._connect()) as db:
        assert not db.execute("SELECT 1 FROM observations LIMIT 1").fetchone()
        # Model an old writer winning between the caller's check and the lock.
        with closing(cat._connect()) as legacy, legacy:
            legacy.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (b"b" * 20, "archive", "Legacy film", _row()["license"], 42, 100, 100))
        cat._ensure_title_index(db, empty_only=True)
        assert not _index_exists(db)
        cat._ensure_title_index(db)
        assert _index_exists(db)
        assert db.execute("SELECT count(*) FROM title_index").fetchone() == (1,)


def test_missing_fts_preserves_first_observation(tmp_path, monkeypatch):
    cat = Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: 100)
    calls = []

    def unsupported(db, *, empty_only=False):
        calls.append(empty_only)
        raise sqlite3.OperationalError("no such module: fts5")

    monkeypatch.setattr(Catalogue, "_ensure_title_index", staticmethod(unsupported))
    assert cat.observe("archive", [_row()]) == 1
    assert calls == [True]
    assert cat.lookup(_row()["id"])[0]["title"] == "Open film"
