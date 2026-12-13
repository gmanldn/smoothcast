"""#411: replica store and manager - convergence, TTL states, recovery."""
from __future__ import annotations

from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_folders as lf
import library_index_v2 as li
import library_replication as lr
import replica_manager as rm
import replica_store as rs


class Origin:
    """A real indexer exposed through the replication builders (no HTTP)."""

    def __init__(self, tmp, name="o"):
        self.lib = tmp / name
        self.lib.mkdir()
        self.idx = li.LibraryIndexer(tmp / f"{name}.sqlite3", probe=lambda p: {})
        self.idx.set_folders([lf.LibraryFolder("f_1", str(self.lib), "Music", "music", True)])
        self.n = 0
        self.calls = []
        self.fail_after: int | None = None

    def add(self, count=1):
        for _ in range(count):
            self.n += 1
            (self.lib / f"t{self.n}.mp3").write_bytes(bytes([self.n % 250 + 1]) * (30 + self.n))
        self.idx.scan_all()

    def remove(self, rng):
        files = sorted(self.lib.glob("*.mp3"))
        if files:
            rng.choice(files).unlink()
            self.idx.scan_all()

    def shared_keys(self):
        return {e["content_key"] for e in self.idx.snapshot_page(None, 5000, shared_only=True)[0]}

    def fetch(self, origin_id, path, params):
        self.calls.append(path)
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise OSError("network down")
        if path == "/mesh/library/changes":
            return lr.build_changes_response(self.idx, params["epoch"], params["since"], params.get("limit", 5000))
        return lr.build_snapshot_response(self.idx, params.get("cursor"), params.get("limit", 5000))


def manager(tmp, origin, now, **kw):
    store = rs.ReplicaStore(tmp / "replicas.sqlite3", clock=lambda: now[0])
    mgr = rm.ReplicaManager(store, origin.fetch, clock=lambda: now[0], **kw)
    return store, mgr


@pytest.mark.parametrize("seed", range(100))
def test_replica_converges_for_any_interleaving(tmp_path, seed):
    rng = random.Random(seed)
    origin = Origin(tmp_path)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "Study", None)
    origin.add(rng.randint(1, 4))
    for _ in range(rng.randint(3, 8)):
        action = rng.choice(["add", "remove", "sync", "sync", "restart", "dup"])
        if action == "add":
            origin.add(rng.randint(1, 3))
        elif action == "remove":
            origin.remove(rng)
        elif action == "sync":
            mgr.sync("o1")
        elif action == "restart":
            store.close()
            store, mgr = manager(tmp_path, origin, now)
        else:
            mgr.sync("o1")
            mgr.sync("o1")
    assert mgr.sync("o1")
    assert store.keys("o1") == origin.shared_keys(), f"seed {seed}"


def test_state_transitions_fresh_stale_offline_evicted(tmp_path):
    origin = Origin(tmp_path)
    origin.add(2)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "Study", {"epoch": "?", "seq": 0})
    mgr.tick()
    assert store.origin("o1")["state"] == "fresh" and len(store.keys("o1")) == 2
    now[0] += rm.OFFLINE_AFTER + 1
    mgr.tick()
    assert store.origin("o1")["state"] == "offline"
    mgr.on_peer_seen("o1", "Study")
    now[0] += rm.SOFT_TTL + 1
    mgr.on_peer_seen("o1", "Study")
    assert mgr.state_of(store.origin("o1"), now[0]) == "stale"
    now[0] += rm.HARD_TTL + 1
    mgr.tick()
    assert store.origin("o1") is None and store.keys("o1") == set()


def test_epoch_change_discards_replica_and_resnapshots(tmp_path):
    origin = Origin(tmp_path)
    origin.add(3)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "S")
    assert mgr.sync("o1") and len(store.keys("o1")) == 3
    origin.idx._set_meta("epoch", "new-epoch")           # origin reinstalled
    origin.n += 10
    origin.add(1)
    assert mgr.sync("o1")
    assert store.origin("o1")["epoch"] == "new-epoch" and store.keys("o1") == origin.shared_keys()


def test_crash_mid_snapshot_resumes_from_cursor(tmp_path, monkeypatch):
    monkeypatch.setattr(rm, "PAGE", 3)
    origin = Origin(tmp_path)
    origin.add(8)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "S")
    origin.fail_after = 1                                # one page then the network dies
    assert not mgr.sync("o1")
    row = store.origin("o1")
    assert row["snapshot_active"] == 1 and row["snapshot_cursor"]
    origin.fail_after = None
    origin.calls.clear()
    store.close()
    store, mgr = manager(tmp_path, origin, now)
    now[0] += 3600                                       # past the failure backoff
    assert mgr.sync("o1")
    assert origin.calls[0] == "/mesh/library/snapshot"   # resumed, not restarted from changes
    assert store.keys("o1") == origin.shared_keys()


def test_corrupt_database_recovers_and_resyncs(tmp_path):
    origin = Origin(tmp_path)
    origin.add(2)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "S")
    mgr.sync("o1")
    store.close()
    (tmp_path / "replicas.sqlite3").write_bytes(b"not a database" * 100)
    store, mgr = manager(tmp_path, origin, now)
    assert store.recovered and list(tmp_path.glob("replicas.sqlite3.corrupt-*"))
    mgr.on_peer_seen("o1", "S")
    assert mgr.sync("o1") and store.keys("o1") == origin.shared_keys()


def test_malformed_page_is_discarded_with_backoff(tmp_path):
    origin = Origin(tmp_path)
    origin.add(2)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "S")
    real = origin.fetch

    def bad(origin_id, path, params):
        status, body = real(origin_id, path, params)
        if path == "/mesh/library/snapshot":
            body["entries"][0]["title"] = "x" * 900       # oversized string
        return status, body

    mgr.fetch = bad
    assert not mgr.sync("o1")
    assert store.keys("o1") == set()
    row = store.origin("o1")
    assert row["fail_count"] == 1 and row["backoff_until"] == now[0] + 60
    mgr.tick()                                           # inside backoff: no new attempt
    assert store.origin("o1")["fail_count"] == 1


def test_busy_defers_sync_entirely(tmp_path):
    origin = Origin(tmp_path)
    origin.add(2)
    now = [1000.0]
    busy = [True]
    store, mgr = manager(tmp_path, origin, now, busy=lambda: busy[0])
    mgr.on_peer_seen("o1", "S")
    assert not mgr.sync("o1") and origin.calls == []     # transcoding: nothing fetched
    busy[0] = False
    assert mgr.sync("o1") and store.keys("o1") == origin.shared_keys()


def test_large_pages_are_throttled_to_the_bandwidth_cap(tmp_path):
    slept = []
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    big = {"epoch": "e", "at_seq": 0, "next": None,
           "entries": [{"content_key": f"qh:{i}", "kind": "music", "title": "t" * 400}
                       for i in range(400)]}               # ~170 KB of JSON
    mgr = rm.ReplicaManager(store, lambda *_: (200, big), sleep=slept.append, bandwidth=100_000)
    mgr.on_peer_seen("o1", "S")
    mgr.store.conn.execute("UPDATE origins SET epoch=NULL")
    assert mgr._get("o1", "/mesh/library/snapshot", {})[0] == 200
    assert len(slept) == 1 and 1.0 < slept[0] < 3.0       # size / 100 KB/s


def test_unshared_folder_disappears_from_replica(tmp_path):
    origin = Origin(tmp_path)
    origin.add(3)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "S")
    mgr.sync("o1")
    folder = origin.idx._folders[0]
    origin.idx.set_folders([lf.LibraryFolder(folder.id, folder.path, folder.label, folder.kind, False)])
    assert mgr.sync("o1") and store.keys("o1") == set()


def test_origin_cap_evicts_least_recently_seen(tmp_path):
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    for i in range(rs.MAX_ORIGINS + 3):
        store.touch_origin(f"o{i}", f"N{i}", float(i))
    ids = {o["origin_id"] for o in store.origins()}
    assert len(ids) == rs.MAX_ORIGINS and "o0" not in ids and f"o{rs.MAX_ORIGINS + 2}" in ids


def test_peer_text_with_lone_surrogates_is_stored_not_fatal(tmp_path):
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    store.touch_origin("o1", "Lounge \udcff PC", 1.0)
    store.touch_origin("o1", "Lounge \udcff PC", 2.0)
    entry = {"content_key": "k1", "kind": "video", "title": "Film \ud800", "rel_path": "a\udcffb.mkv"}
    store.apply_snapshot_page("o1", "e1", [entry], None, 1, 3.0)
    assert store.origin("o1")["name"] == "\ufdd0Lounge \\udcff PC"
    row = store.conn.execute("SELECT title, rel_path FROM rentries").fetchone()
    assert tuple(row) == ("\ufdd0Film \\ud800", "\ufdd0a\\udcffb.mkv")


def test_distinct_surrogate_peer_names_do_not_collide(tmp_path):
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    store.touch_origin("o1", "Den \udcff", 1.0)
    store.touch_origin("o2", "Den \udcfe", 1.0)
    store.touch_origin("o3", "Den ?", 1.0)
    store.touch_origin("o4", "Den \\udcff", 1.0)
    names = {o["origin_id"]: o["name"] for o in store.origins()}
    assert len(set(names.values())) == 4
    assert names["o3"] == "Den ?" and names["o4"] == "Den \\udcff"
    store.apply_snapshot_page("o1", "e", [{"content_key": "k\udcff", "kind": "video"},
                                          {"content_key": "k\udcfe", "kind": "video"}],
                              None, 1, 2.0)
    assert store.origin("o1")["entry_count"] == 2
    store.apply_changes("o1", "e", [{"op": "delete", "content_key": "k\udcff"}], 2, 3.0)
    assert len(store.keys("o1")) == 1


def test_replica_row_cap_rejects_snapshot_without_advancing_generation(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "MAX_ENTRIES_PER_ORIGIN", 1)
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    store.touch_origin("o1", "Study", 1.0)
    first = {"content_key": "k1", "kind": "video", "title": "Old"}
    store.apply_snapshot_page("o1", "e1", [first], "next", 1, 2.0)

    updated = {**first, "title": "Updated"}
    extra = {"content_key": "k2", "kind": "video", "title": "Over cap"}
    with pytest.raises(rs.ReplicaCapacityError):
        store.apply_snapshot_page("o1", "e1", [updated, extra], None, 2, 3.0)

    rows = store.conn.execute(
        "SELECT content_key,title FROM rentries WHERE origin_id='o1'").fetchall()
    assert rows == [("k1", "Old")]
    origin = store.origin("o1")
    assert origin["seq"] == 0 and origin["snapshot_cursor"] == "next"
    assert origin["snapshot_active"] == 1
    store.close()


def test_replica_row_cap_rolls_back_changes_that_cannot_fit(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "MAX_ENTRIES_PER_ORIGIN", 1)
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    store.touch_origin("o1", "Study", 1.0)
    store.apply_snapshot_page(
        "o1", "e1", [{"content_key": "k1", "kind": "video", "title": "Old"}],
        None, 1, 2.0)

    with pytest.raises(rs.ReplicaCapacityError):
        store.apply_changes("o1", "e1", [
            {"op": "upsert", "entry": {"content_key": "k1", "kind": "video", "title": "Updated"}},
            {"op": "upsert", "entry": {"content_key": "k2", "kind": "video", "title": "Over cap"}},
        ], 2, 3.0)

    rows = store.conn.execute(
        "SELECT content_key,title FROM rentries WHERE origin_id='o1'").fetchall()
    assert rows == [("k1", "Old")]
    assert store.origin("o1")["seq"] == 1
    store.close()


def test_replica_over_capacity_remains_stale_and_backs_off(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "MAX_ENTRIES_PER_ORIGIN", 1)
    origin = Origin(tmp_path)
    origin.add(2)
    now = [1000.0]
    store, mgr = manager(tmp_path, origin, now)
    mgr.on_peer_seen("o1", "Study")

    assert not mgr.sync("o1")
    row = store.origin("o1")
    assert row["state"] == "stale"
    assert row["epoch"] is None and row["seq"] == 0
    assert row["backoff_until"] > now[0]
    calls = len(origin.calls)
    assert mgr.tick() == []
    assert len(origin.calls) == calls
    store.close()


def test_locked_replica_database_is_never_replaced(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "replicas.sqlite3"
    store = rs.ReplicaStore(path)
    store.touch_origin("peer", "Remembered peer", 1000.0)
    store.close()
    before = path.read_bytes()
    connect = sqlite3.connect

    def connect_nowait(*args, **kwargs):
        kwargs["timeout"] = 0
        return connect(*args, **kwargs)

    with closing(connect(path)) as blocker:
        blocker.execute("BEGIN EXCLUSIVE")
        with monkeypatch.context() as patch:
            patch.setattr(rs.sqlite3, "connect", connect_nowait)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                rs.ReplicaStore(path)
        blocker.rollback()
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("replicas.sqlite3.corrupt-*"))
    reopened = rs.ReplicaStore(path)
    try:
        assert not reopened.recovered
        assert reopened.origin("peer")["name"] == "Remembered peer"
    finally:
        reopened.close()


@pytest.mark.parametrize("message", [
    "database or disk is full", "attempt to write a readonly database",
    "disk I/O error", "no such module: fts5", "unknown error",
])
def test_noncorruption_replica_open_failure_preserves_existing_file(tmp_path, monkeypatch, message):
    import sqlite3

    path = tmp_path / "replicas.sqlite3"
    rs.ReplicaStore(path).close()
    before = path.read_bytes()

    def fail(self):
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(rs.ReplicaStore, "_connect", fail)
    with pytest.raises(sqlite3.OperationalError):
        rs.ReplicaStore(path)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("replicas.sqlite3.corrupt-*"))


def test_replica_page_counts_once_and_preserves_cap_and_search(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "MAX_ENTRIES_PER_ORIGIN", 2)
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    store.touch_origin("o", "Peer", 1.0)
    counts = []
    original = store._count

    def counted(origin):
        counts.append(origin)
        return original(origin)

    def entry(key, title):
        return {"content_key": key, "kind": "video", "title": title, "sort_title": title.lower()}

    monkeypatch.setattr(store, "_count", counted)
    try:
        with pytest.raises(rs.ReplicaCapacityError):
            store.apply_snapshot_page("o", "e", [entry("a", "Old"), entry("a", "Updated"),
                                                   entry("b", "Second"), entry("c", "Rejected")],
                                      None, 4, 2.0)
        assert counts == ["o"]
        assert store.keys("o") == set()
        assert store.origin("o")["entry_count"] == 0
        store.apply_snapshot_page("o", "e", [entry("a", "Old"), entry("a", "Updated"),
                                               entry("b", "Second")], None, 3, 2.0)
        counts.clear()
        store.apply_changes("o", "e", [
            {"op": "delete", "content_key": "absent"},
            {"op": "delete", "content_key": "a"},
            {"op": "delete", "content_key": "a"},
            {"op": "upsert", "entry": entry("c", "New")},
        ], 9, 3.0)
        assert counts == ["o"]
        assert store.keys("o") == {"b", "c"}
        assert store.origin("o")["entry_count"] == 2
        assert store.origin("o")["seq"] == 9
        assert store.conn.execute("SELECT title FROM rentries_fts WHERE rentries_fts MATCH 'new'").fetchall() == [("New",)]
        assert not store.conn.execute("SELECT title FROM rentries_fts WHERE rentries_fts MATCH 'updated'").fetchall()
        counts.clear()
        with pytest.raises(rs.ReplicaCapacityError):
            store.apply_changes("o", "e", [
                {"op": "upsert", "entry": entry("d", "Over cap")},
            ], 10, 4.0)
        assert counts == ["o"]
        assert store.keys("o") == {"b", "c"}
        assert store.origin("o")["seq"] == 9
    finally:
        store.close()


def test_failed_page_cannot_be_committed_by_concurrent_peer_touch(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    import sqlite3

    path = tmp_path / "r.sqlite3"
    store = rs.ReplicaStore(path)
    store.touch_origin("o", "Before", 1.0)
    page_entered, touch_started, release = Event(), Event(), Event()
    original = store._put

    def fail_after_insert(origin, entry):
        original(origin, entry)
        page_entered.set()
        assert release.wait(5)
        raise sqlite3.OperationalError("injected page failure")

    def touch():
        touch_started.set()
        store.touch_origin("o", "After", 3.0)

    monkeypatch.setattr(store, "_put", fail_after_insert)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            page = executor.submit(store.apply_snapshot_page, "o", "e",
                                   [{"content_key": "a", "kind": "video", "title": "Uncommitted"}],
                                   None, 1, 2.0)
            try:
                assert page_entered.wait(5)
                peer = executor.submit(touch)
                assert touch_started.wait(5)
                with pytest.raises(TimeoutError):
                    peer.result(timeout=0.1)
            finally:
                release.set()
            with pytest.raises(sqlite3.OperationalError, match="injected page failure"):
                page.result(timeout=5)
            peer.result(timeout=5)
        assert store.keys("o") == set()
        assert store.origin("o")["name"] == "After"
        assert store.origin("o")["seq"] == 0
        assert not store.conn.execute("SELECT title FROM rentries_fts WHERE rentries_fts MATCH 'uncommitted'").fetchall()
    finally:
        store.close()
    reopened = rs.ReplicaStore(path)
    try:
        assert reopened.keys("o") == set()
        assert reopened.origin("o")["name"] == "After"
    finally:
        reopened.close()


def test_snapshot_epoch_replacement_counts_remaining_rows_not_old_cursor(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "MAX_ENTRIES_PER_ORIGIN", 1)
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    try:
        store.touch_origin("o", "Peer", 1.0)
        store.apply_snapshot_page("o", "old", [{"content_key": "a"}], "next", 1, 2.0)
        store.apply_snapshot_page("o", "new", [{"content_key": "b"}], None, 2, 3.0)
        assert store.keys("o") == {"b"}
        assert store.origin("o")["entry_count"] == 1
        assert store.origin("o")["epoch"] == "new"
    finally:
        store.close()


def test_identical_replica_replay_only_writes_sequence_receipt(tmp_path):
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    try:
        store.touch_origin("peer", "Peer", 1.0)
        entry = {"content_key": "a", "kind": "video", "title": "Original",
                 "sort_title": "original", "duration": 600, "rel_path": "old.mp4"}
        store.apply_snapshot_page("peer", "e", [entry], None, 1, 2.0)
        before = store.conn.total_changes
        store.apply_changes("peer", "e", [
            {"op": "upsert", "entry": dict(entry)},
            {"op": "upsert", "entry": {**entry, "duration": 600.0}},
        ], 3, 3.0)
        assert store.conn.total_changes - before == 1  # only the origin receipt
        assert store.origin("peer")["seq"] == 3
        assert store.origin("peer")["entry_count"] == 1
        assert store.conn.execute(
            "SELECT title FROM rentries_fts WHERE rentries_fts MATCH 'original'").fetchall() == [("Original",)]
    finally:
        store.close()


@pytest.mark.parametrize("change", [
    {"rel_path": "new.mp4"},
    {"duration": None},
    {"title": "Replacement", "sort_title": "replacement"},
    {"artist": "New artist"},
])
def test_replica_replay_comparison_preserves_real_changes(tmp_path, change):
    store = rs.ReplicaStore(tmp_path / "r.sqlite3")
    try:
        store.touch_origin("peer", "Peer", 1.0)
        entry = {"content_key": "a", "kind": "video", "title": "Original",
                 "sort_title": "original", "duration": 600, "rel_path": "old.mp4"}
        store.apply_snapshot_page("peer", "e", [entry], None, 1, 2.0)
        updated = {**entry, **change}
        store.apply_changes("peer", "e", [{"op": "upsert", "entry": updated}], 2, 3.0)
        cur = store.conn.execute("SELECT * FROM rentries")
        record = dict(zip((column[0] for column in cur.description), cur.fetchone()))
        assert all(record[field] == value for field, value in updated.items())
        assert store.origin("peer")["entry_count"] == 1
        token = updated["title"].lower()
        assert store.conn.execute(
            "SELECT title FROM rentries_fts WHERE rentries_fts MATCH ?", (token,)).fetchall() == [(updated["title"],)]
        assert store.conn.execute(
            "SELECT sort_title FROM rentries_tri WHERE rentries_tri MATCH ?",
            (token[:4],)).fetchall() == [(updated["sort_title"],)]
        if "title" in change:
            assert not store.conn.execute(
                "SELECT title FROM rentries_fts WHERE rentries_fts MATCH 'original'").fetchall()
            assert not store.conn.execute(
                "SELECT sort_title FROM rentries_tri WHERE rentries_tri MATCH 'orig'").fetchall()
    finally:
        store.close()


@pytest.mark.parametrize("existing", [False, True])
def test_replica_schema_failure_rolls_back_all_ddl_and_allows_retry(tmp_path, monkeypatch, existing):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "replica.sqlite3"
    if existing:
        original = rs.ReplicaStore(path)
        original.touch_origin("peer", "Study", 1000.0)
        original.close()
    before = path.read_bytes() if existing else None
    with monkeypatch.context() as patch:
        patch.setattr(rs, "SCHEMA", rs.SCHEMA + """
CREATE TABLE candidate_migration(id INTEGER);
CREATE VIRTUAL TABLE impossible_migration USING nonexistent_test_module(text);
""")
        with pytest.raises(sqlite3.OperationalError, match="no such module"):
            rs.ReplicaStore(path)
    assert not list(tmp_path.glob("replica.sqlite3.corrupt-*"))
    if existing:
        assert path.read_bytes() == before
    with closing(sqlite3.connect(path)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "candidate_migration" not in tables
        if not existing:
            assert not tables
    reopened = rs.ReplicaStore(path)
    try:
        assert not reopened.recovered
        if existing:
            assert reopened.origin("peer")["name"] == "Study"
    finally:
        reopened.close()
