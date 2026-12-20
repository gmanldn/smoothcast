"""Peer replica search folds Ærø/Łódź like the local index (#5762)."""
from __future__ import annotations

import sqlite3

import replica_store
import search_engine


def _store(tmp_path):
    return replica_store.ReplicaStore(tmp_path / "replicas.sqlite3")


def _entries(*titles):
    return [{"content_key": f"k{i}", "kind": "video", "title": t, "sort_title": t.lower()}
            for i, t in enumerate(titles)]


def _find(conn, text):
    res = search_engine.search(conn, text, source=search_engine.REPLICA)
    return sorted(i["title"] for g in res["groups"] for i in g["items"])


def _fill(store):
    store.touch_origin("o1", "peer", 1.0)
    store.apply_snapshot_page("o1", "e", _entries("Ærø Holiday", "Łódź", "Plain"), None, 1, 2.0)


def test_ascii_query_finds_folded_peer_titles(tmp_path):
    store = _store(tmp_path)
    _fill(store)
    assert _find(store.conn, "aero") == ["Ærø Holiday"]
    assert _find(store.conn, "lodz") == ["Łódź"]
    assert _find(store.conn, "ærø") == ["Ærø Holiday"]
    # trigram index (substring) is folded too
    assert _find(store.conn, "ero hol") == ["Ærø Holiday"]
    # delete trigger must remove the folded tokens it inserted
    store.conn.execute("DELETE FROM rentries WHERE origin_id='o1'")
    store.conn.commit()
    assert _find(store.conn, "aero") == []


def test_old_unfolded_replica_is_rebuilt_on_open(tmp_path):
    store = _store(tmp_path)
    _fill(store)
    conn = store.conn
    conn.executescript("""DROP TRIGGER rentries_ai; DROP TRIGGER rentries_ad;
        DROP TABLE rentries_fts; DROP TABLE rentries_tri; DROP VIEW rentries_fold;
        CREATE VIRTUAL TABLE rentries_fts USING fts5(title, show, artist, album, album_artist,
          genre, content='rentries', tokenize='unicode61 remove_diacritics 2');
        CREATE VIRTUAL TABLE rentries_tri USING fts5(sort_title, content='rentries',
          tokenize='trigram');
        INSERT INTO rentries_fts(rentries_fts) VALUES('rebuild');
        INSERT INTO rentries_tri(rentries_tri) VALUES('rebuild');""")
    assert _find(conn, "aero") == []  # old index cannot fold
    conn.close()
    reopened = _store(tmp_path)
    assert _find(reopened.conn, "aero") == ["Ærø Holiday"]
    assert _find(reopened.conn, "plain") == ["Plain"]
    assert reopened.conn.execute("SELECT COUNT(*) FROM rentries").fetchone()[0] == 3
    reopened.conn.close()
    again = sqlite3.connect(tmp_path / "replicas.sqlite3")
    assert "rentries_fold" in again.execute(
        "SELECT sql FROM sqlite_master WHERE name='rentries_fts'").fetchone()[0]
