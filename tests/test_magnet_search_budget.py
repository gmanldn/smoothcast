"""Retained search fallback has a separate bounded SQLite execution budget."""
import sqlite3

import magnet_catalogue as mc


def test_unranked_fallback_still_has_an_execution_deadline(tmp_path, monkeypatch):
    path = tmp_path / "catalogue.sqlite"
    path.touch()
    now = [0.0]
    monkeypatch.setattr(mc.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(mc.Catalogue, "_ensure_title_index", staticmethod(lambda db: None))
    calls = []

    def rows(db, expression, allowed, limit, *, ranked):
        calls.append(ranked)
        if ranked:
            now[0] = 1.0
            raise sqlite3.OperationalError("interrupted")
        now[0] = 10.0
        # Force SQLite to invoke its actual progress handler, rather than
        # simulate the effect of the cancellation callback in a mock.
        db.execute("WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL "
                   "SELECT x+1 FROM n WHERE x<10000) SELECT sum(x) FROM n").fetchone()
        return [{"id": "ab" * 20, "provider": "archive", "title": "Open film"}]

    monkeypatch.setattr(mc.Catalogue, "_fts_rows", staticmethod(rows))
    assert mc.Catalogue(path).search("open film") == []
    assert calls == [True, False]


def test_fast_fallback_preserves_partial_results(tmp_path, monkeypatch):
    path = tmp_path / "catalogue.sqlite"
    path.touch()
    now = [0.0]
    monkeypatch.setattr(mc.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(mc.Catalogue, "_ensure_title_index", staticmethod(lambda db: None))

    def rows(db, expression, allowed, limit, *, ranked):
        if ranked:
            now[0] = 1.0
            raise sqlite3.OperationalError("interrupted")
        return [{"id": "ab" * 20, "provider": "archive", "title": "Open film"}]

    monkeypatch.setattr(mc.Catalogue, "_fts_rows", staticmethod(rows))
    result = mc.Catalogue(path).search("open film")
    assert len(result) == 1 and result[0]["source"] == "Cached archive"
    assert result[0]["seeders"] is None
