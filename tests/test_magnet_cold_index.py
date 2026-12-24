"""An interrupted cold FTS build must not hide usable retained public records."""
import sqlite3
from contextlib import closing

import magnet_catalogue as mc


def _catalogue(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE observations (infohash BLOB, provider TEXT, title TEXT, "
                   "license TEXT, size INTEGER, last_seen INTEGER)")
        db.execute("CREATE TABLE observation_details (infohash BLOB, provider TEXT, title TEXT, "
                   "license TEXT, size INTEGER, last_seen INTEGER, kind TEXT, archive_id TEXT)")
        for provider, digest in (("archive", b"a" * 20), ("webtorrent", b"b" * 20)):
            db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?)",
                       (digest, provider, "Open film", "https://creativecommons.org/licenses/by/4.0/", 42, 100))
    return mc.Catalogue(path)


def _interrupt_migration(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(mc.time, "monotonic", lambda: now[0])

    def build(db):
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE title_index (x INTEGER)")
            now[0] = 1.0
            db.execute("WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL "
                       "SELECT x+1 FROM n WHERE x<10000) SELECT sum(x) FROM n").fetchone()

    monkeypatch.setattr(mc.Catalogue, "_ensure_title_index", staticmethod(build))
    return now


def test_interrupted_index_build_falls_back_to_allowed_retained_records(tmp_path, monkeypatch):
    cat = _catalogue(tmp_path)
    _interrupt_migration(monkeypatch)
    result = cat.search("open film", providers=("archive",), limit=1)
    assert len(result) == 1 and result[0]["id"] == (b"a" * 20).hex()
    assert result[0]["provider"] == "archive" and result[0]["seeders"] is None
    assert result[0]["seed_provenance"] == "unknown"
    with closing(sqlite3.connect(cat.path)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name='title_index'").fetchone() is None


def test_cold_index_fallback_cannot_remove_execution_deadline(tmp_path, monkeypatch):
    cat = _catalogue(tmp_path)
    now = _interrupt_migration(monkeypatch)
    calls = []

    def slow(db, terms, allowed):
        calls.append(allowed)
        now[0] = 10.0
        db.execute("WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL "
                   "SELECT x+1 FROM n WHERE x<10000) SELECT sum(x) FROM n").fetchone()
        return [{"id": "ab" * 20, "provider": "archive", "title": "Open film"}]

    monkeypatch.setattr(mc.Catalogue, "_like_rows", staticmethod(slow))
    assert cat.search("open film", providers=("archive",)) == []
    assert calls == [("archive",)]
