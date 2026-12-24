"""Bounded disk-lane admission and cold catalogue reads, no network."""
from concurrent.futures import Future
from contextlib import closing
import sqlite3

import pytest

import magnet_index_migration as migration
from magnet_catalogue import Catalogue


class Scope:
    cancelled = False


class Runtime:
    def __init__(self):
        self.jobs = []
        self.future = Future()

    def scope(self, deadline):
        assert deadline == 1.0
        return Scope()

    def submit(self, lane, scope, work):
        assert lane == "disk"
        self.jobs.append((scope, work))
        return self.future


def test_single_flight_and_release_after_cancellation():
    runtime = Runtime()
    assert migration.schedule(lambda: None, runtime)
    assert not migration.schedule(lambda: None, runtime)
    assert len(runtime.jobs) == 1
    runtime.future.cancel()
    another = Runtime()
    assert migration.schedule(lambda: None, another)
    another.future.cancel()


def test_rejected_admission_releases_slot():
    runtime = Runtime()
    runtime.future = None
    assert not migration.schedule(lambda: None, runtime)
    another = Runtime()
    assert migration.schedule(lambda: None, another)
    another.future.cancel()


def test_cancelled_scope_does_not_open_database():
    scope = Scope()
    scope.cancelled = True
    assert not migration.run_slice(lambda: pytest.fail("opened after cancellation"), scope)


def test_slice_bounds_batches_and_resumes(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE observations (infohash BLOB, provider TEXT, title TEXT, PRIMARY KEY(infohash,provider)) WITHOUT ROWID")
        db.executemany("INSERT INTO observations VALUES (?, 'archive', 'Open film')",
                       ((i.to_bytes(20, 'big'),) for i in range(1, 2051)))
    def connect():
        return sqlite3.connect(path)

    assert not migration.run_slice(connect, Scope())
    with closing(connect()) as db:
        assert db.execute("SELECT count(*) FROM sc_title_stage_keys").fetchone() == (2048,)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='title_index'").fetchone()
    assert migration.run_slice(connect, Scope())
    with closing(connect()) as db:
        assert db.execute("SELECT count(*) FROM title_index").fetchone() == (2050,)


def test_cold_search_requests_maintenance_without_inline_index(tmp_path, monkeypatch):
    cat = Catalogue(tmp_path / "catalogue.sqlite", clock=lambda: 100)
    with closing(cat._connect()) as db, db:
        db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (b'a'*20, "archive", "Open film", "https://creativecommons.org/licenses/by/4.0/", 42, 100, 100))
    calls = []
    monkeypatch.setattr(Catalogue, "_ensure_title_index", staticmethod(lambda db: pytest.fail("inline build")))
    rows = cat.search("open film", providers=("archive",), on_cold_index=lambda: calls.append(1))
    assert calls == [1]
    assert len(rows) == 1 and rows[0]["seeders"] is None and rows[0]["provider"] == "archive"
    with closing(cat._connect()) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='title_index'").fetchone()


def test_submission_exception_releases_slot():
    class Broken(Runtime):
        def submit(self, lane, scope, work):
            raise RuntimeError("closed")

    assert not migration.schedule(lambda: None, Broken())
    another = Runtime()
    assert migration.schedule(lambda: None, another)
    another.future.cancel()


def test_public_cached_results_queues_bounded_cold_migration(tmp_path, monkeypatch):
    import magnet_catalogue as mc

    cat = Catalogue(tmp_path / "magnet-catalogue" / "catalogue.sqlite", clock=lambda: 100)
    with closing(cat._connect()) as db, db:
        db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (b'a'*20, "archive", "Open film", "https://creativecommons.org/licenses/by/4.0/", 42, 100, 100))
    runtime = Runtime()
    monkeypatch.setattr(mc.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(mc.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(Catalogue, "_ensure_title_index", staticmethod(lambda db: pytest.fail("inline build")))
    policy = {"archive": True, "webtorrent": False, "result_limit": 8}
    try:
        assert len(mc.cached_results("open film", policy)) == 1
        assert len(runtime.jobs) == 1
        scope, work = runtime.jobs[0]
        assert work(scope)
        runtime.future.set_result(True)
        with closing(cat._connect()) as db:
            assert db.execute("SELECT count(*) FROM title_index").fetchone() == (1,)
        assert len(mc.cached_results("open film", policy)) == 1
        assert len(runtime.jobs) == 1
    finally:
        if not runtime.future.done():
            runtime.future.cancel()
