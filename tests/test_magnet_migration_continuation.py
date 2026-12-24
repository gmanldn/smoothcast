"""Migration continuation yields between jobs and never retries failed work."""
from concurrent.futures import Future
from contextlib import closing
import sqlite3

import magnet_index_migration as migration


class Scope:
    cancelled = False


class Runtime:
    def __init__(self):
        self.jobs = []
        self.reject = False

    def scope(self, deadline):
        assert deadline == 1.0
        return Scope()

    def submit(self, lane, scope, work):
        assert lane == "disk"
        if self.reject:
            return None
        future = Future()
        self.jobs.append((scope, work, future))
        return future

    def finish(self, n):
        scope, work, future = self.jobs[n]
        future.set_result(work(scope))


def test_progress_queues_continuation_without_another_search(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE observations (infohash BLOB, provider TEXT, title TEXT, PRIMARY KEY(infohash,provider)) WITHOUT ROWID")
        db.executemany("INSERT INTO observations VALUES (?, 'archive', 'Open film')",
                       ((i.to_bytes(20, 'big'),) for i in range(1, 2051)))
    runtime = Runtime()

    def connect():
        return sqlite3.connect(path)

    try:
        assert migration.schedule(connect, runtime)
        runtime.finish(0)
        assert len(runtime.jobs) == 2
        assert not migration.schedule(connect, runtime)
        with closing(connect()) as db:
            assert db.execute("SELECT count(*) FROM sc_title_stage_keys").fetchone() == (2048,)
        runtime.finish(1)
        assert len(runtime.jobs) == 2
        with closing(connect()) as db:
            assert db.execute("SELECT count(*) FROM title_index").fetchone() == (2050,)
        assert migration.schedule(connect, runtime)
    finally:
        for _, _, future in runtime.jobs:
            future.cancel()


def test_database_failure_does_not_requeue():
    runtime = Runtime()

    def unavailable():
        raise sqlite3.OperationalError("locked")

    assert migration.schedule(unavailable, runtime)
    runtime.finish(0)
    assert len(runtime.jobs) == 1
    assert migration.schedule(unavailable, runtime)
    runtime.jobs[1][2].cancel()


def test_cancelled_scope_stops_even_after_productive_slice(monkeypatch):
    runtime = Runtime()

    def progress(connect, scope):
        scope.cancelled = True
        return False

    monkeypatch.setattr(migration, "_run_slice", progress)
    assert migration.schedule(lambda: None, runtime)
    runtime.finish(0)
    assert len(runtime.jobs) == 1
    assert migration.schedule(lambda: None, runtime)
    runtime.jobs[1][2].cancel()


def test_rejected_continuation_releases_admission(monkeypatch):
    runtime = Runtime()
    monkeypatch.setattr(migration, "_run_slice", lambda *_: False)
    assert migration.schedule(lambda: None, runtime)
    runtime.reject = True
    runtime.finish(0)
    assert len(runtime.jobs) == 1
    another = Runtime()
    assert migration.schedule(lambda: None, another)
    another.jobs[0][2].cancel()


def test_immediate_completions_are_bounded_and_nonrecursive(monkeypatch):
    class Immediate(Runtime):
        def submit(self, lane, scope, work):
            future = super().submit(lane, scope, work)
            future.set_result(work(scope))
            return future

    monkeypatch.setattr(migration, "_run_slice", lambda *_: False)
    runtime = Immediate()
    assert migration.schedule(lambda: None, runtime)
    assert len(runtime.jobs) == migration.MAX_SLICES
    another = Runtime()
    assert migration.schedule(lambda: None, another)
    another.jobs[0][2].cancel()
