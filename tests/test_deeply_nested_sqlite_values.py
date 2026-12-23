"""Deeply nested JSON inside a cache database column is a miss, never a RecursionError."""
from __future__ import annotations

import sqlite3

DEEP = "[" * 200_000


def test_external_metadata_cache_hot_row_nested_json_is_a_miss(tmp_path):
    import external_metadata_cache as emc
    path, query = tmp_path / "m.db", ("film", "Heat", 1995, 0)
    cache = emc.MetadataCache(path, clock=lambda: 100.0)
    assert cache.put(query, {"kind": "film", "title": "Heat", "year": 1995, "provider": "Apple",
                             "provider_id": 5, "confidence": 0.99,
                             "match_basis": "exact_title_year_unique"})
    assert cache.get(query) is not None
    with sqlite3.connect(path) as db:
        db.execute("UPDATE external_metadata_v2 SET metadata=?", (DEEP,))
    # There is no instance-local projection (#8578): the same reader sees the damaged row.
    assert cache.get(query) is None


def test_external_metadata_cache_legacy_row_nested_json_is_not_upgraded():
    import external_metadata_cache as emc
    assert emc.MetadataCache._upgrade_legacy(("music", "t", "a", ""), DEEP) is None


def test_library_index_technical_facts_nested_column_is_empty(tmp_path):
    import library_index_v2 as lib
    indexer = lib.LibraryIndexer(tmp_path / "lib.db")
    with indexer._lock:
        indexer._conn.execute(
            "INSERT INTO entries(content_key, folder_id, rel_path, kind, title, sort_title, size,"
            " mtime_ns, updated_seq, technical_facts) VALUES ('k1','f','r','video','t','t',1,1,1,?)",
            (DEEP,))
    assert indexer.technical_facts("k1") == {}


def test_media_knowledge_observations_nested_row_is_skipped(tmp_path):
    import media_knowledge as mk
    store = mk.MediaKnowledge(tmp_path / "k.db", clock=lambda: 1000.0)
    assert store.record_observation("title:x", "{}") is not None
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE receiver_facts_v1 SET facts=?", (DEEP,))
    assert store.observations("title:x") == []
