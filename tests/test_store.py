

def test_unframed_mode_preserves_an_established_json_object(tmp_path):
    import json
    from store import Store

    path = tmp_path / "legacy.json"
    record = Store(path, schema=None)
    assert record.write({"session": "play", "position": 12})
    assert json.loads(path.read_text()) == {"session": "play", "position": 12}
    assert record.read() == {"session": "play", "position": 12}


def test_corrupt_file_is_quarantined_not_reread(tmp_path):
    from store import Store
    path = tmp_path / "x.json"
    path.write_text("{not json")
    assert Store(path).read({"a": 1}) == {"a": 1}
    assert not path.exists() and (tmp_path / "x.json.corrupt").read_text() == "{not json"
    assert Store(path).write({"b": 2}) and Store(path).read() == {"b": 2}


def test_failed_write_reports_a_typed_reason(tmp_path):
    import errno
    from store import Store, classify_error
    assert classify_error(OSError(errno.ENOSPC, "x")) == "disk_full"
    assert classify_error(OSError(errno.EACCES, "x")) == "permission_denied"
    blocker = tmp_path / "file"
    blocker.write_text("x")
    store = Store(blocker / "sub" / "x.json")
    assert store.write({"a": 1}) is False and store.last_error in ("io_error", "permission_denied")
    ok = Store(tmp_path / "ok.json")
    assert ok.write({"a": 1}) and ok.last_error is None


def test_quarantine_is_recorded_for_a_startup_notice(tmp_path):
    import store
    store.QUARANTINED.clear()
    path = tmp_path / "y.json"
    path.write_text("[1")
    store.Store(path).read()
    assert store.QUARANTINED == ["y.json"]
    store.QUARANTINED.clear()


def test_write_classifies_real_disk_full_and_permission_failures(tmp_path, monkeypatch):
    import errno
    import store

    path = tmp_path / "record.json"
    value = store.Store(path)
    real_fsync = store.os.fsync

    def disk_full(_fd):
        raise OSError(errno.ENOSPC, "no space left")

    monkeypatch.setattr(store.os, "fsync", disk_full)
    assert value.write({"a": 1}) is False
    assert value.last_error == "disk_full"
    assert not path.exists()

    def denied(_fd):
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(store.os, "fsync", denied)
    assert value.write({"a": 1}) is False
    assert value.last_error == "permission_denied"
    assert not path.exists()

    monkeypatch.setattr(store.os, "fsync", real_fsync)
    assert value.write({"a": 1}) is True
    assert value.last_error is None


def test_update_is_atomic_across_processes(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "src"
    record = tmp_path / "shared.json"
    workers = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[1]); import store; "
                "record = store.Store(Path(sys.argv[2])); "
                "[record.update(lambda d: d.__setitem__('count', d.get('count', 0) + 1)) "
                "for _ in range(int(sys.argv[3]))]",
                str(source),
                str(record),
                "60",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    for worker in workers:
        stdout, stderr = worker.communicate(timeout=30)
        assert worker.returncode == 0, f"{stdout}\n{stderr}"

    from store import Store

    assert Store(record).read()["count"] == 240
    assert record.with_name(record.name + ".lock").exists()


def test_lock_file_creation_failure_is_reported(tmp_path, monkeypatch):
    import errno
    import store

    record = store.Store(tmp_path / "unwritable" / "record.json")

    def disk_full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "no space left")

    monkeypatch.setattr(store.os, "open", disk_full)
    assert not record.write({"count": 1})
    assert record.last_error == "disk_full"


def test_future_schema_is_set_aside_with_catalogue_code_never_crashes(tmp_path):
    import json
    import errors
    from store import Store
    path = tmp_path / "f.json"
    path.write_text(json.dumps({"_schema": 99, "a": 1}))
    assert Store(path, schema=2).read({"d": 1}) == {"d": 1}
    assert not path.exists()
    assert json.loads((tmp_path / "f.json.future").read_text())["a"] == 1
    assert any(e[1] == "app.store_future_schema" for e in errors._RECENT)
    assert Store(path, schema=2).write({"b": 2}) and Store(path, schema=2).read() == {"b": 2}
    assert (tmp_path / "f.json.future").exists()


def test_set_aside_record_does_not_reach_the_next_test():
    """Runs after the future-schema test above, which sets ``f.json`` aside (#9276)."""
    import store
    assert store.set_aside_notice() is None


def test_set_aside_notice_names_future_and_corrupt_files(tmp_path, monkeypatch):
    import json
    import store
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    assert store.set_aside_notice() is None
    (tmp_path / "new.json").write_text(json.dumps({"_schema": 99, "a": 1}))
    (tmp_path / "bad.json").write_text("{nope")
    assert store.Store(tmp_path / "new.json", schema=1).read() == {}
    assert store.Store(tmp_path / "bad.json", schema=1).read() == {}
    assert (tmp_path / "new.json.future").exists()
    notice = store.set_aside_notice()
    assert "new.json" in notice and "bad.json" in notice and "newer" in notice


def test_durable_json_writers_are_on_store_or_explicitly_exempt():
    """#701: raw json.dump/os.replace in src/ must be on this reviewed allowlist."""
    import re
    from pathlib import Path
    exempt = {
        "store.py",               # the layer itself
        "streamer_generation.py", # directory swap of HLS staging, not a JSON record
        "demo_session.py",        # fresh O_EXCL config in a throwaway demo dir
        "dlna.py",                # media cache rename
        "hls_cache_migration.py", # marker written O_EXCL inside a staging dir renamed whole
        "portal_uploads.py",      # upload partial -> final rename
    }
    pattern = re.compile(r"json\.dump\(|os\.replace\(")
    found = {p.name for p in (Path(__file__).resolve().parents[1] / "src").glob("*.py")
             if pattern.search(p.read_text(encoding="utf-8"))}
    assert found <= exempt, f"new raw durable writer(s) outside Store: {sorted(found - exempt)}"


def test_retired_store_locks_are_reclaimed_without_losing_live_lock(tmp_path):
    import gc
    import weakref
    import store

    live = store.Store(tmp_path / "live.json")
    refs = [weakref.ref(store.Store(tmp_path / f"{index}.json")._lock)
            for index in range(3000)]
    gc.collect()
    assert all(ref() is None for ref in refs)
    assert store.Store(tmp_path / "live.json")._lock is live._lock


def test_repeated_store_lookup_does_not_allocate_spare_locks(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    import store

    allocations = []

    def counted():
        allocations.append(1)
        return threading.RLock()

    monkeypatch.setattr(store, "threading", SimpleNamespace(RLock=counted))
    path = tmp_path / "record.json"
    live = store.Store(path)
    for _ in range(500):
        assert store.Store(path)._lock is live._lock
    assert len(allocations) == 1


def test_concurrent_store_construction_preserves_normalised_lock_identity(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import store

    barrier = Barrier(8)

    def construct(index):
        barrier.wait(timeout=10)
        path = tmp_path / "unused" / ".." / "record.json" if index % 2 else tmp_path / "record.json"
        return store.Store(path)

    with ThreadPoolExecutor(max_workers=8) as executor:
        live = list(executor.map(construct, range(8)))
    assert all(record._lock is live[0]._lock for record in live)
    assert store.Store(tmp_path / "other.json")._lock is not live[0]._lock


def test_sqlite_corruption_classifier_prefers_primary_result_codes():
    import sqlite3
    from store import is_sqlite_corruption

    for code in (1, 5, 6, 8, 10, 13, 14, 5 | (2 << 8), 11, 26, 11 | (2 << 8)):
        exc = sqlite3.DatabaseError("database disk image is malformed")
        exc.sqlite_errorcode = code
        assert is_sqlite_corruption(exc) == (code & 0xff in (11, 26))


def test_sqlite_corruption_classifier_legacy_messages_are_narrow():
    import sqlite3
    from store import is_sqlite_corruption

    for message in ("database is locked", "database or disk is full", "no such module: fts5",
                    "disk I/O error", "unknown", "database disk image is malformed",
                    "file is not a database"):
        assert is_sqlite_corruption(sqlite3.DatabaseError(message)) == (
            message in ("database disk image is malformed", "file is not a database"))
    assert not is_sqlite_corruption(OSError("file is not a database"))


def test_exclusive_create_without_hard_links_never_leaves_a_torn_target(tmp_path, monkeypatch):
    """#5144: a full disk during the no-hard-link fallback must not publish a partial file."""
    import errno
    import os
    import pytest
    import store

    target = tmp_path / "secret"
    monkeypatch.setattr(store.os, "link", lambda *a, **k: (_ for _ in ()).throw(
        OSError(errno.EPERM, "no hard links")))
    real_fdopen = os.fdopen

    class Full:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()

        def write(self, data):
            self.handle.write(data[:2])
            self.handle.flush()
            raise OSError(errno.ENOSPC, "No space left")

    monkeypatch.setattr(store.os, "fdopen", lambda *a, **k: Full(real_fdopen(*a, **k)))
    with pytest.raises(OSError) as info:
        store.create_exclusive(target, b"0123456789")
    assert info.value.errno == errno.ENOSPC
    assert not target.exists()  # a later creator must not lose to a torn file
    monkeypatch.undo()
    store.create_exclusive(target, b"0123456789")
    assert target.read_bytes() == b"0123456789"


def test_cache_delete_retries_locked_copy_without_skipping_other_copies(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    import mesh_cache_forget as cache

    key = "qh:" + "a" * 32
    locked, idle, part, other = [tmp_path / name for name in (
        key[3:] + ".mp4", key[3:] + ".mkv", key[3:] + ".mp4.part", "b" * 32 + ".mp4")]
    for path in (locked, idle, part, other):
        path.write_bytes(b"fixture")
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=tmp_path))
    real_unlink = Path.unlink

    def deny_one(path, *args, **kwargs):
        if path == locked:
            raise PermissionError("locked cache copy")
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_one)
        assert cache.forget(server, key) == 1
        assert locked.is_file() and not idle.exists()
        assert server.mesh_cache_pending == {key}
        assert cache.sweep(server) == 0 and server.mesh_cache_pending == {key}
    assert cache.sweep(server) == 1
    assert not locked.exists() and server.mesh_cache_pending == set()
    assert part.read_bytes() == other.read_bytes() == b"fixture"


def test_cache_delete_retries_unreadable_directory_after_playback_ends(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    import mesh_cache_forget as cache

    key = "qh:" + "c" * 32
    copy = tmp_path / (key[3:] + ".mp4")
    copy.write_bytes(b"fixture")
    playing = [str(copy)]
    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=tmp_path),
                             uploads=SimpleNamespace(_active_playback_path=lambda: playing[0]))
    assert cache.forget(server, key) == 0
    assert server.mesh_cache_pending == {key} and copy.is_file()
    playing[0] = None

    real_iterdir = Path.iterdir
    attempted = []

    def deny_directory(path):
        # pathlib's implementation differs across supported Python versions.
        # Inject the filesystem failure at the boundary the production code uses.
        if path == tmp_path:
            attempted.append(path)
            raise PermissionError("cache directory unreadable")
        return real_iterdir(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", deny_directory)
        assert cache.sweep(server) == 0
        assert attempted == [tmp_path]
        assert server.mesh_cache_pending == {key} and copy.is_file()
    assert cache.sweep(server) == 1
    assert server.mesh_cache_pending == set() and not copy.exists()
    assert cache.sweep(server) == 0


def test_cache_delete_does_not_enqueue_missing_directory_or_invalid_key(tmp_path):
    from types import SimpleNamespace

    import mesh_cache_forget as cache

    server = SimpleNamespace(library_browser=SimpleNamespace(cache_dir=tmp_path / "absent"))
    assert cache.forget(server, "qh:" + "d" * 32) == 0
    assert cache.forget(server, "../other") == 0
    assert not getattr(server, "mesh_cache_pending", set())


def test_pending_copy_journal_concurrent_admissions_and_completions(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    import pending_copies

    keys = [f"qh:{i:032x}" for i in range(8)]

    def run_together(actions):
        barrier = Barrier(len(actions))

        def run(action):
            barrier.wait(timeout=10)
            action()

        with ThreadPoolExecutor(max_workers=len(actions)) as executor:
            list(executor.map(run, actions))

    run_together([lambda key=key: pending_copies.add(tmp_path, key, "next", "Alex")
                  for key in keys])
    assert {row["key"] for row in pending_copies.load(tmp_path)} == set(keys)
    run_together([lambda key=key: pending_copies.remove(tmp_path, key)
                  for key in keys[4:]])
    assert {row["key"] for row in pending_copies.load(tmp_path)} == set(keys[:4])

    # Concurrent completions must not erase newly admitted intents. The
    # journal never exceeds its capacity even if every admission wins first.
    run_together([lambda key=key: pending_copies.remove(tmp_path, key)
                  for key in keys[:2]]
                 + [lambda key=key: pending_copies.add(tmp_path, key, "next", "Alex")
                    for key in keys[4:]])
    assert {row["key"] for row in pending_copies.load(tmp_path)} == set(keys[2:])


def test_pending_copy_journal_isolates_malformed_rows_and_bounds_clock_skew(tmp_path):
    import json

    import pending_copies

    now = 10000.0
    age = pending_copies.MAX_AGE_S
    def row(key, placement="next", at=now):
        return {"key": key, "placement": placement, "at": at, "contributor": "Alex"}

    path = tmp_path / pending_copies.NAME
    records = [
        row("good"), row("bad-list", ["next"]), row("bad-dict", {"next": True}),
        None, row("expired", at=now-age), row("bool", at=True),
        row("nan", at=float("nan")), row("inf", at=float("inf")),
        row("huge", at=10**400), row("future", at=now+age+1),
        row("clock-rollback", at=now+30), row("last"),
    ]
    path.write_text(json.dumps(records), encoding="utf-8")
    assert [r["key"] for r in pending_copies.load(tmp_path, now=now)] == [
        "good", "clock-rollback", "last",
    ]
    path.write_text("[" * 2000 + "]" * 2000, encoding="utf-8")
    assert pending_copies.load(tmp_path, now=now) == []


def test_mesh_eviction_preserves_pending_intents_at_tight_and_zero_budget(tmp_path):
    import house_fetch
    import pending_copies

    key = "qh:" + "a" * 32
    pending_copies.add(tmp_path, key, "next", "Alex")
    journal = tmp_path / pending_copies.NAME
    before = journal.read_bytes()
    media = tmp_path / ("b" * 32 + ".mkv")
    media.write_bytes(b"x" * 64)
    partial = tmp_path / ("a" * 32 + ".mkv.part")
    partial.write_bytes(b"unfinished")
    assert house_fetch.evict(tmp_path, 64) == []
    assert journal.read_bytes() == before and media.exists()
    assert house_fetch.evict(tmp_path, 0) == [media.name]
    assert pending_copies.load(tmp_path)[0]["key"] == key
    assert journal.read_bytes() == before and partial.read_bytes() == b"unfinished"


def test_mesh_eviction_cannot_delete_an_inflight_journal_atomic_write(tmp_path, monkeypatch):
    import house_fetch
    import pending_copies
    import store

    first, second = "qh:" + "a" * 32, "qh:" + "b" * 32
    pending_copies.add(tmp_path, first, "next", "Alex")
    media = tmp_path / ("c" * 32 + ".mkv")
    media.write_bytes(b"cache")
    journal = tmp_path / pending_copies.NAME
    real_replace = store.replace_bytes
    removed = []

    def during_publish(path, payload, **kwargs):
        def trim():
            removed.extend(house_fetch.evict(tmp_path, 0))
            assert journal.exists()
            assert len(list(tmp_path.glob(f".{journal.name}-*.tmp"))) == 1

        real_replace(path, payload, before_replace=trim, **kwargs)

    monkeypatch.setattr(store, "replace_bytes", during_publish)
    pending_copies.add(tmp_path, second, "append", "Sam")
    assert removed == [media.name]
    assert [row["key"] for row in pending_copies.load(tmp_path)] == [first, second]
    assert not list(tmp_path.glob(f".{journal.name}-*.tmp"))


def test_tracker_refresh_admission_survives_runtime_settlement(monkeypatch):
    """Queued cancellation/expiry must not permanently disable refresh."""
    from concurrent.futures import Future
    from threading import Lock
    from types import SimpleNamespace

    import pytest
    import task_runtime
    import tracker_book as tb

    for outcome in ("cancelled", "expired", "completed", "failed", "declined",
                    "submit_error", "opted_out", "disabled"):
        guard = Lock()
        enabled = [outcome != "disabled"]
        future = Future()
        jobs, refreshed = [], []
        book = SimpleNamespace(enabled=lambda enabled=enabled: enabled[0], due=lambda: True,
                               due_sources=lambda: ("fixture",),
                               due_for_probe=lambda limit: [])

        def submit(lane, scope, work, outcome=outcome, jobs=jobs, future=future):
            assert lane == "network"
            jobs.append(work)
            if outcome == "declined":
                return None
            if outcome == "submit_error":
                raise RuntimeError("executor closed")
            return future

        with monkeypatch.context() as mp:
            mp.setattr(tb, "_REFRESH_LOCK", guard)
            mp.setattr(task_runtime, "shared", lambda: SimpleNamespace(
                scope=lambda **kw: task_runtime.Scope(**kw), submit=submit))
            mp.setattr(tb, "refresh", lambda fetch, book, refreshed=refreshed, **kwargs: refreshed.append(book))
            def fetch(*_):
                return b""
            if outcome == "submit_error":
                with pytest.raises(RuntimeError, match="executor closed"):
                    tb.refresh_in_background(fetch, book)
            elif outcome in ("declined", "disabled"):
                assert not tb.refresh_in_background(fetch, book)
            else:
                assert tb.refresh_in_background(fetch, book)
                assert not tb.refresh_in_background(fetch, book)
                assert len(jobs) == 1
                assert guard.locked()
                if outcome == "cancelled":
                    assert future.cancel()
                elif outcome == "expired":
                    # Runtime.check() failed before invoking the worker body.
                    future.set_result(None)
                elif outcome == "failed":
                    future.set_exception(RuntimeError("worker failed"))
                else:
                    if outcome == "opted_out":
                        enabled[0] = False
                    future.set_result(jobs[0](task_runtime.Scope()))
            assert not guard.locked(), outcome
            assert refreshed == ([book] if outcome == "completed" else [])
            if outcome == "disabled":
                assert not jobs


def test_tracker_feed_retry_is_independent_and_survives_restart(tmp_path, monkeypatch):
    from concurrent.futures import Future
    from types import SimpleNamespace

    import task_runtime
    import tracker_book as tb

    now = [2 * tb.REFRESH_SECONDS]
    path = tmp_path / "book.json"
    failed = "newtrackon-stable"
    calls = []
    available = [False]
    by_url = {url: name for name, (url, _) in tb.SOURCES.items()}

    def fetch(url, limit):
        name = by_url[url]
        calls.append(name)
        if name == failed and not available[0]:
            raise OSError("fixture failure")
        return ("https://" + name + ".example.org/announce\n").encode()

    def submit(lane, scope, fn):
        assert lane == "network"
        future = Future()
        future.set_result(fn(scope))
        return future

    monkeypatch.setattr(task_runtime, "shared", lambda: SimpleNamespace(
        scope=lambda **kw: task_runtime.Scope(**kw), submit=submit))

    def book():
        return tb.Book(path, clock=lambda: now[0])

    assert tb.refresh_in_background(fetch, book())
    assert calls == list(tb.SOURCES)
    assert len(book().ranked()) == len(tb.SOURCES) - 1
    assert not book().due()
    now[0] += tb.RETRY_SECONDS - 1
    assert not tb.refresh_in_background(fetch, book())
    now[0] += 1
    assert book().due()
    assert book().due_sources() == (failed,)
    calls.clear()
    before = book().ranked()
    assert tb.refresh_in_background(fetch, book())
    assert calls == [failed]
    assert {url for url, _ in book().ranked()} == {url for url, _ in before}
    assert not book().due()

    now[0] += tb.RETRY_SECONDS
    available[0] = True
    calls.clear()
    assert tb.refresh_in_background(fetch, book())
    assert calls == [failed]
    assert len(book().ranked()) == len(tb.SOURCES)
    assert not book().due()

    now[0] += tb.REFRESH_SECONDS - 2 * tb.RETRY_SECONDS
    calls.clear()
    assert tb.refresh_in_background(fetch, book())
    assert calls == [name for name in tb.SOURCES if name != failed]
    assert not book().due()

    # Clock rollback and legacy books retain bounded, sensible scheduling.
    now[0] -= 2 * tb.REFRESH_SECONDS
    assert set(book().due_sources()) == set(tb.SOURCES)
    old = tb.Book(tmp_path / "old.json", clock=lambda: 100000.0)
    assert old.store.write({"last_attempt": 99999.0, "last_success": 99999.0})
    assert not old.due()
