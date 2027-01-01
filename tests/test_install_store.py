"""Durable per-install SQLite state: identity, migrations and failure boundaries (#820)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import pathlib
import os
import sqlite3
import time

import pytest

import install_store


@pytest.fixture
def ordinary_user(monkeypatch):
    """Root may not write the default store: act as an ordinary user whoever runs the tests."""
    monkeypatch.setattr(install_store, "_privileged_owner", lambda: None)


def _v1_database(path, *, install_id="fixed-install-id", first_seen="1000000000.0"):
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute(
            "CREATE TABLE activity (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "occurred_at REAL NOT NULL, event_type TEXT NOT NULL, details_json TEXT NOT NULL)")
        connection.execute("CREATE INDEX activity_time_idx ON activity(occurred_at, id)")
        connection.executemany(
            "INSERT INTO metadata(key, value) VALUES (?, ?)",
            (("install_id", install_id), ("first_seen", first_seen)))
        connection.execute("PRAGMA user_version=1")
        connection.commit()
    finally:
        connection.close()
    return path


def _user_version(path):
    connection = sqlite3.connect(path)
    try:
        return connection.execute("PRAGMA user_version").fetchone()[0]
    finally:
        connection.close()


def test_initialize_twice_and_concurrently_keeps_one_identity(tmp_path):
    target = tmp_path / "state" / "install.sqlite3"
    first = install_store.initialize(target)
    second = install_store.initialize(target)
    assert first["install_id"] == second["install_id"]
    assert first["first_seen"] == second["first_seen"]
    assert _user_version(target) == install_store.SCHEMA_VERSION

    fresh = tmp_path / "concurrent" / "install.sqlite3"
    with ThreadPoolExecutor(max_workers=4) as pool:
        facts = list(pool.map(lambda _n: install_store.initialize(fresh), range(4)))
    assert len({row["install_id"] for row in facts}) == 1
    assert len({row["first_seen"] for row in facts}) == 1
    assert _user_version(fresh) == install_store.SCHEMA_VERSION


def test_wal_switch_retries_after_a_transient_lock():
    class _Flaky:
        def __init__(self):
            self.calls = 0

        def execute(self, sql, *_args):
            if sql.startswith("PRAGMA journal_mode"):
                self.calls += 1
                if self.calls == 1:
                    raise sqlite3.OperationalError("database is locked")

    connection = _Flaky()
    install_store._enable_write_ahead_log(connection)
    assert connection.calls == 2  # retried once, then succeeded


def test_wal_switch_gives_up_without_failing_the_open(monkeypatch):
    class _AlwaysLocked:
        def __init__(self):
            self.calls = 0

        def execute(self, sql, *_args):
            assert sql.startswith("PRAGMA journal_mode")
            self.calls += 1
            raise sqlite3.OperationalError("database is locked")

    connection = _AlwaysLocked()
    monkeypatch.setattr(install_store, "_WAL_ATTEMPTS", 3)
    install_store._enable_write_ahead_log(connection)  # must not raise
    assert connection.calls == 3


def test_writer_admission_shares_budget_across_wal_and_begin(monkeypatch, tmp_path):
    clock = [10.0]
    statements = []

    class Connection:
        closed = False

        def execute(self, sql):
            statements.append(sql)
            if sql == "PRAGMA journal_mode=WAL":
                # Simulate scheduler delay during contention, independent of
                # machine speed and without sleeping for real.
                clock[0] += 0.4
                raise sqlite3.OperationalError("database is locked")
            if sql == "BEGIN IMMEDIATE":
                raise sqlite3.OperationalError("database is locked")

        def close(self):
            self.closed = True

    connection = Connection()
    def connect(path, *, timeout, isolation_level):
        assert timeout == 0 and isolation_level is None
        return connection

    monkeypatch.setattr(install_store.sqlite3, "connect", connect)
    monkeypatch.setattr(install_store.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(install_store.time, "sleep",
                        lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        install_store._connect(tmp_path / "store")
    assert statements[0] == "PRAGMA busy_timeout=0"
    assert statements.count("PRAGMA journal_mode=WAL") < install_store._WAL_ATTEMPTS
    assert statements[-2:] == ["PRAGMA busy_timeout=0", "BEGIN IMMEDIATE"]
    assert connection.closed


@pytest.mark.parametrize("sql", ["PRAGMA synchronous=NORMAL", "BEGIN IMMEDIATE"])
def test_admission_retry_never_restarts_after_scheduler_delay(monkeypatch, sql):
    clock = [10.0]
    calls = []

    class Connection:
        def execute(self, statement):
            calls.append(statement)
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(install_store.time, "monotonic", lambda: clock[0])
    def delayed_sleep(seconds):
        assert 0 < seconds <= install_store._WAL_RETRY_SECONDS
        clock[0] += seconds + 2.0
    monkeypatch.setattr(install_store.time, "sleep", delayed_sleep)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        install_store._admit_statement(Connection(), sql, 11.5)
    assert calls == [sql]


def test_admission_retries_transient_lock_but_not_io_errors(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(install_store.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(install_store.time, "sleep",
                        lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    class Connection:
        def __init__(self, error):
            self.error = error
            self.calls = 0

        def execute(self, sql):
            self.calls += 1
            if self.calls == 1:
                raise self.error

    locked = Connection(sqlite3.OperationalError("database table is locked"))
    install_store._admit_statement(locked, "BEGIN IMMEDIATE", 11.5)
    assert locked.calls == 2
    broken = Connection(sqlite3.OperationalError("disk I/O error"))
    before = clock[0]
    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        install_store._admit_statement(broken, "BEGIN IMMEDIATE", 11.5)
    assert broken.calls == 1 and clock[0] == before


def test_writer_busy_handler_disabled_until_transaction_admission(tmp_path, monkeypatch):
    target = tmp_path / "store"
    real_connect = sqlite3.connect
    statements = []

    class TracedConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            statements.append(sql)
            return super().execute(sql, *args)

    monkeypatch.setattr(install_store.sqlite3, "connect",
                        lambda *args, **kwargs: real_connect(
                            *args, factory=TracedConnection, **kwargs))
    connection = install_store._connect(target)
    try:
        assert connection.in_transaction
        begin = statements.index("BEGIN IMMEDIATE")
        assert all(sql == "PRAGMA busy_timeout=0" for sql in statements[:begin]
                   if sql.startswith("PRAGMA busy_timeout="))
        assert statements[begin + 1] == f"PRAGMA busy_timeout={install_store.BUSY_TIMEOUT_MS}"
    finally:
        connection.rollback()
        connection.close()


def test_v1_store_migrates_without_losing_install_identity(tmp_path):
    target = _v1_database(tmp_path / "install.sqlite3")
    facts = install_store.initialize(target)
    assert _user_version(target) == install_store.SCHEMA_VERSION
    assert facts["install_id"] == "fixed-install-id"

    state = install_store.installed_state(target)
    assert state["install_id"] == "fixed-install-id"
    assert state["installed_version"] == "unknown"
    assert state["installed_revision"] == "unknown"
    assert state["last_successful_activation_at"] is None
    assert state["first_installed_at"] == datetime.fromtimestamp(
        1_000_000_000.0, timezone.utc).isoformat(timespec="seconds")


def test_failed_migration_rolls_back_and_can_be_retried(tmp_path):
    target = _v1_database(tmp_path / "install.sqlite3")
    connection = sqlite3.connect(target)
    try:
        connection.execute("CREATE TABLE installed_state (wrong TEXT)")
        connection.commit()
    finally:
        connection.close()
    before = install_store.metadata(target)

    with pytest.raises(sqlite3.OperationalError):
        install_store.initialize(target)

    assert _user_version(target) == 1
    assert install_store.metadata(target) == before

    connection = sqlite3.connect(target)
    try:
        connection.execute("DROP TABLE installed_state")
        connection.commit()
    finally:
        connection.close()
    assert install_store.initialize(target)["install_id"] == "fixed-install-id"


def test_newer_schema_is_refused_without_writing_or_resetting(tmp_path):
    target = tmp_path / "install.sqlite3"
    connection = sqlite3.connect(target)
    try:
        connection.execute("CREATE TABLE sentinel (value TEXT NOT NULL)")
        connection.execute("INSERT INTO sentinel(value) VALUES ('keep-me')")
        connection.execute("PRAGMA user_version=99")
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RuntimeError, match="newer"):
        install_store.initialize(target)

    connection = sqlite3.connect(target)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 99
        assert connection.execute("SELECT value FROM sentinel").fetchone()[0] == "keep-me"
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='installed_state'").fetchone() is None
    finally:
        connection.close()


def test_older_reader_inspects_a_newer_schema_without_writing(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    # Present a database written by a newer build in the default journal mode,
    # so any journal-mode switch by a reader would be observable on disk.
    connection = sqlite3.connect(target)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA user_version=99")
        connection.commit()
    finally:
        connection.close()
    for sidecar in ("install.sqlite3-wal", "install.sqlite3-shm"):
        (tmp_path / sidecar).unlink(missing_ok=True)
    original = target.read_bytes()

    assert install_store.metadata(target)["schema_version"] == str(install_store.SCHEMA_VERSION)
    assert install_store.installed_state(target)["install_id"]
    assert install_store.recent_activity(
        path=target, limit=1)[0]["event_type"] == "application_start"

    assert target.read_bytes() == original
    assert _user_version(target) == 99
    assert not (tmp_path / "install.sqlite3-wal").exists()
    assert not (tmp_path / "install.sqlite3-shm").exists()


def test_record_activation_requires_an_initialized_schema(tmp_path):
    target = tmp_path / "install.sqlite3"
    with pytest.raises(RuntimeError, match="not initialized"):
        install_store.record_successful_activation(path=target, build_revision="a" * 40)
    connection = sqlite3.connect(target)
    try:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='installed_state'").fetchone() is None
    finally:
        connection.close()


def test_record_activation_updates_installed_identity_only(tmp_path):
    target = tmp_path / "install.sqlite3"
    facts = install_store.initialize(target)
    before = install_store.installed_state(target)
    install_store.record_successful_activation(
        path=target, app_version="2.3.99", build_revision="b" * 40,
        package_family="wheel", channel="develop")

    state = install_store.installed_state(target)
    assert state["install_id"] == facts["install_id"]
    assert state["first_installed_at"] == before["first_installed_at"]
    assert state["installed_version"] == "2.3.99"
    assert state["installed_revision"] == "b" * 40
    assert state["package_family"] == "wheel"
    assert state["update_channel"] == "develop"
    assert state["last_successful_activation_at"]
    assert install_store.recent_activity(path=target, limit=1)[0]["event_type"] == "activation_success"


def test_corrupt_store_is_reported_and_preserved(tmp_path):
    target = tmp_path / "install.sqlite3"
    target.write_bytes(b"this is not a sqlite database")
    with pytest.raises(sqlite3.DatabaseError):
        install_store.initialize(target)
    assert target.read_bytes() == b"this is not a sqlite database"


def test_locked_store_times_out_without_corrupting_state(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    before = install_store.installed_state(target)
    metadata_before = install_store.metadata(target)
    blocker = sqlite3.connect(target, isolation_level=None)
    try:
        blocker.execute("PRAGMA journal_mode=WAL")
        blocker.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            install_store.initialize(target)
        assert time.monotonic() - started < 4.0
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert install_store.installed_state(target) == before
    assert install_store.metadata(target) == metadata_before


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="permission checks need an unprivileged user")
def test_read_only_store_fails_without_replacing_it(tmp_path):
    parent = tmp_path / "readonly"
    parent.mkdir()
    target = parent / "install.sqlite3"
    install_store.initialize(target)
    original = target.read_bytes()
    os.chmod(target, 0o400)
    try:
        with pytest.raises((OSError, sqlite3.OperationalError)):
            install_store.initialize(target)
    finally:
        os.chmod(target, 0o600)
    assert target.read_bytes() == original

@pytest.mark.usefixtures("ordinary_user")
def test_confirmed_switch_is_recorded_from_the_activation_ready_path(tmp_path, monkeypatch):
    import daemon_launch
    import version

    target = tmp_path / "install.sqlite3"
    ready = tmp_path / "ready"
    commit = "c" * 40
    monkeypatch.setattr(install_store, "database_path", lambda *_a, **_k: target)
    monkeypatch.setattr(version, "RUNNING_REVISION", commit)
    monkeypatch.setattr(version, "publish_live_revision", lambda *_a, **_k: True)

    daemon_launch.publish_build_identity({"SMOOTHCAST_ACTIVATION_READY": str(ready)})

    assert ready.read_text(encoding="ascii") == commit
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
    state = install_store.installed_state(target)
    assert state["installed_revision"] == commit
    assert state["last_successful_activation_at"]


def _starts(target):
    return install_store.activity_summary(path=target)["by_type"].get("application_start", 0)


def test_only_the_launch_records_application_start(tmp_path):
    """Store setup for later callers must not add a start row (#2351)."""
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    install_store.initialize(target, record_start=False)
    install_store.initialize(target, record_start=False)
    assert _starts(target) == 1
    install_store.initialize(target)                  # a genuine second launch
    assert _starts(target) == 2


def test_record_start_false_still_creates_and_migrates_the_store(tmp_path):
    target = tmp_path / "fresh" / "install.sqlite3"
    facts = install_store.initialize(target, record_start=False)
    assert facts["install_id"]
    assert _user_version(target) == install_store.SCHEMA_VERSION
    assert _starts(target) == 0


@pytest.mark.usefixtures("ordinary_user")
def test_activation_in_a_launched_process_keeps_one_start_per_stop(tmp_path, monkeypatch):
    """Launch, confirm two activations, stop: one start and one stop (#2351)."""
    import daemon_launch
    import version

    target = tmp_path / "install.sqlite3"
    monkeypatch.setattr(install_store, "database_path", lambda *_a, **_k: target)
    monkeypatch.setattr(install_store, "start_activity_recorder", lambda **_k: None)
    monkeypatch.setattr(version, "publish_live_revision", lambda *_a, **_k: True)

    install_store.initialize()                        # process launch
    for commit in ("e" * 40, "f" * 40):
        monkeypatch.setattr(version, "RUNNING_REVISION", commit)
        daemon_launch.publish_build_identity(
            {"SMOOTHCAST_ACTIVATION_READY": str(tmp_path / "ready")})
    install_store.note_shutdown()

    by_type = install_store.activity_summary(path=target)["by_type"]
    assert by_type["application_start"] == 1
    assert by_type["application_stop"] == 1
    assert install_store.installed_state(target)["installed_revision"] == "f" * 40


def test_activation_record_failure_never_blocks_publication(tmp_path, monkeypatch):
    import daemon_launch
    import version

    ready = tmp_path / "ready"
    monkeypatch.setattr(version, "RUNNING_REVISION", "d" * 40)
    monkeypatch.setattr(version, "publish_live_revision", lambda *_a, **_k: True)
    monkeypatch.setattr(install_store, "initialize",
                        lambda *_a, **_k: (_ for _ in ()).throw(OSError("store down")))

    daemon_launch.publish_build_identity({"SMOOTHCAST_ACTIVATION_READY": str(ready)})

    assert ready.read_text(encoding="ascii") == "d" * 40


def test_activity_older_than_retention_is_pruned_on_write(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    install_store.append_activity("recent", {"n": 1}, path=target)
    with sqlite3.connect(target) as connection:
        connection.execute("UPDATE activity SET occurred_at = ?",
                           (time.time() - install_store.ACTIVITY_MAX_AGE_S - 60,))
    install_store.append_activity("fresh", {}, path=target)
    assert [row["event_type"] for row in install_store.recent_activity(path=target)] == ["fresh"]


def test_append_activity_batch_prunes_once_and_keeps_newest_order(tmp_path, monkeypatch):
    target = tmp_path / "install.sqlite3"
    monkeypatch.setattr(install_store, "ACTIVITY_LIMIT", 3)
    install_store.initialize(target, record_start=False)

    written = install_store.append_activity_batch(tuple(
        ("cast_start", {"duration_ms": value}) for value in range(5)), path=target)

    rows = install_store.recent_activity(path=target, limit=3)
    assert written == 5
    assert [row["details"]["duration_ms"] for row in rows] == [4, 3, 2]


def test_append_activity_batch_validates_before_writing_any_event(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target, record_start=False)

    with pytest.raises(ValueError, match="event_type"):
        install_store.append_activity_batch((("valid", {}), ("", {})), path=target)

    assert install_store.recent_activity(path=target) == []


def test_clear_activity_removes_history_but_keeps_install_identity(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    install_store.append_activity("a", {}, path=target)
    install_store.append_activity("b", {}, path=target)
    install_id = install_store.metadata(target)["install_id"]
    removed = install_store.clear_activity(path=target)
    assert removed >= 2
    assert install_store.recent_activity(path=target) == []
    assert install_store.metadata(target)["install_id"] == install_id


def test_clear_activity_on_a_missing_store_is_a_noop(tmp_path):
    target = tmp_path / "absent.sqlite3"
    assert install_store.clear_activity(path=target) == 0
    assert not target.exists()


def test_system_snapshot_is_allowlisted_and_unknown_safe(tmp_path):
    facts = install_store.initialize(tmp_path / "install.sqlite3")
    assert facts["runtime"] and facts["logical_cores"].isdigit()
    assert facts["memory_bucket"] in ("<=2GiB", "<=4GiB", "<=8GiB", "<=16GiB", ">16GiB", "unknown")
    assert facts["media_backends"] in ("ready", "incomplete", "unknown")
    assert facts["ffmpeg_version"] == "unknown" or all(
        part.isdigit() for part in facts["ffmpeg_version"].split("."))
    datetime.fromisoformat(facts["observed_at"])              # a real UTC timestamp
    for key in ("os_name", "architecture", "runtime", "install_kind", "memory_bucket"):
        assert "/" not in facts[key] and "\\" not in facts[key]


def test_media_backend_status_is_bounded_and_never_raises(monkeypatch):
    import media_tools

    monkeypatch.setattr(media_tools, "probe", lambda: {"ok": True, "tools": {}})
    assert install_store._media_backend_status() == "ready"
    monkeypatch.setattr(media_tools, "probe", lambda: {"ok": False, "tools": {}})
    assert install_store._media_backend_status() == "incomplete"

    def boom():
        raise RuntimeError("probe down")

    monkeypatch.setattr(media_tools, "probe", boom)
    assert install_store._media_backend_status() == "unknown"


def test_ffmpeg_version_fact_reads_only_the_cached_probe(monkeypatch):
    import ffmpeg_compat

    monkeypatch.setattr(ffmpeg_compat, "verified_version", lambda: None)
    assert install_store._ffmpeg_version_fact() == "unknown"
    monkeypatch.setattr(ffmpeg_compat, "verified_version", lambda: (6, 0))
    assert install_store._ffmpeg_version_fact() == "6.0"


def test_record_event_is_best_effort_without_a_started_recorder(monkeypatch):
    monkeypatch.setattr(install_store, "_recorder", None)
    assert install_store.record_event("cast_start") is False
    assert install_store.flush_activity() == 0


def test_record_event_queues_and_flush_persists(monkeypatch):
    import activity_recorder
    recorded = []
    monkeypatch.setattr(install_store, "_recorder",
                        activity_recorder.ActivityRecorder(lambda k, d: recorded.append((k, d))))
    assert install_store.record_event("cast_stop", {"reason": "user"})
    assert install_store.flush_activity() == 1
    assert recorded == [("cast_stop", {"reason": "user"})]


def test_record_event_drops_unknown_keys_and_network_values(monkeypatch):
    import activity_recorder
    recorded = []
    monkeypatch.setattr(install_store, "_recorder",
                        activity_recorder.ActivityRecorder(lambda k, d: recorded.append((k, d))))
    assert install_store.record_event("cast_start", {
        "reason": "user",                        # allowlisted scalar, kept
        "protocol": "192.168.1.5",               # allowlisted key, network value -> redacted
        "peer": "http://192.168.1.5:8200/x",     # unknown field -> dropped
        "target": "192.168.1.5",                 # unknown field -> dropped
        "url": "http://example.test/media.mkv",  # unknown field -> dropped
        "nested": {"path": "/media/x.mkv"},      # non-scalar -> dropped
    })
    assert install_store.flush_activity() == 1
    assert recorded == [("cast_start", {"reason": "user", "protocol": "<redacted>"})]


def test_record_event_persists_only_allowlisted_fields(tmp_path, monkeypatch):
    import activity_recorder
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    monkeypatch.setattr(install_store, "_recorder", activity_recorder.ActivityRecorder(
        lambda event_type, details: install_store.append_activity(event_type, details, path=target)))
    install_store.record_event("cast_failure", {
        "reason": "timeout",
        "peer": "http://192.168.1.5:8200/x",
        "media": "/home/alice/movie.mkv",
        "token": "token=SECRET1",
    })
    install_store.flush_activity()
    row = install_store.recent_activity(path=target, limit=1)[0]
    assert row["event_type"] == "cast_failure"
    assert row["details"] == {"reason": "timeout"}


def test_start_activity_recorder_uses_the_runtime_daemon(monkeypatch):
    monkeypatch.setattr(install_store, "_recorder", None)
    calls = {}

    class FakeRuntime:
        def scope(self):
            return "scope"

        def spawn_daemon(self, name, scope, fn):
            calls["name"] = name

    install_store.start_activity_recorder(runtime=FakeRuntime())
    assert calls["name"] == "activity-recorder"
    assert install_store._recorder is not None


def test_install_store_does_not_import_the_diagnostics_that_read_it():
    # The cycle install_store -> developer_command_telemetry -> install_store (#2173)
    # stays cut: the sampler is injected by the caller, never imported here.
    source = pathlib.Path(install_store.__file__).read_text(encoding="utf-8")
    assert "import developer_command_telemetry" not in source


def test_start_activity_recorder_hands_the_injected_sampler_to_the_recorder(monkeypatch):
    import activity_recorder
    monkeypatch.setattr(install_store, "_recorder", None)
    seen = {}
    monkeypatch.setattr(activity_recorder, "start",
                        lambda sink, **kwargs: seen.update(kwargs) or object())
    sampler = lambda: None  # noqa: E731 - identity is what matters
    install_store.start_activity_recorder(after_drain=sampler)
    assert seen["after_drain"] is sampler


def test_activity_details_are_redacted_at_the_store(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    install_store.append_activity("cast_failure", {
        "note": "/home/alice/secret.mkv",
        "token": "token=SECRET1",
        "nested": {"path": "/media/x/y.mkv"},
        "list": ["/home/bob/z.mkv"],
        "build_commit": "d" * 40,
    }, path=target)
    details = install_store.recent_activity(path=target)[0]["details"]
    assert details["note"] == "<path>"
    assert details["token"] == "token=<redacted>"
    assert details["nested"]["path"] == "<path>"
    assert details["list"] == ["<path>"]
    assert details["build_commit"] == "d" * 40        # non-secret values are untouched


def test_activity_summary_counts_by_type(tmp_path):
    target = tmp_path / "install.sqlite3"
    assert install_store.activity_summary(path=target) == {"total": 0, "by_type": {}}
    install_store.initialize(target)
    install_store.append_activity("cast_start", path=target)
    install_store.append_activity("cast_start", path=target)
    install_store.append_activity("cast_stop", path=target)
    summary = install_store.activity_summary(path=target)
    assert summary["by_type"]["cast_start"] == 2
    assert summary["by_type"]["cast_stop"] == 1
    assert summary["total"] == 4                      # includes application_start


def _on_disk_bytes(target):
    """Database plus journal sidecars, the way a disk budget is measured (#822)."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        sidecar = target.with_name(target.name + suffix)
        if sidecar.exists():
            total += sidecar.stat().st_size
    return total


@pytest.mark.usefixtures("ordinary_user")
def test_sustained_rollover_keeps_the_store_within_the_on_disk_budget(tmp_path, monkeypatch):
    """#822: the row cap and retention bound the database plus its journal sidecars."""
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    monkeypatch.setattr(install_store, "database_path", lambda: target)
    monkeypatch.setattr(install_store, "_recorder", None)
    batch_sizes = []
    append_batch = install_store.append_activity_batch

    def record_batch(events):
        batch_sizes.append(len(events))
        return append_batch(events)

    monkeypatch.setattr(install_store, "append_activity_batch", record_batch)

    class Runtime:
        def scope(self):
            return object()

        def spawn_daemon(self, *_args):
            pass

    install_store.start_activity_recorder(runtime=Runtime())
    assert install_store._recorder is not None
    overfill = install_store.ACTIVITY_LIMIT + 200
    for i in range(overfill):
        assert install_store.record_event("cast_start", {"reason": "user", "duration_ms": i})
        if (i + 1) % 200 == 0:
            assert install_store.flush_activity() == 200

    rows = install_store.recent_activity(path=target, limit=install_store.ACTIVITY_LIMIT)
    assert len(rows) == install_store.ACTIVITY_LIMIT            # ring stays capped
    assert rows[0]["details"]["duration_ms"] == overfill - 1    # newest first
    assert rows[-1]["details"]["duration_ms"] == overfill - install_store.ACTIVITY_LIMIT
    assert batch_sizes == [200] * (overfill // 200)             # full cap + 200 via 11 writes
    assert _on_disk_bytes(target) <= 4 * 1024 * 1024            # db + journal sidecars


def test_note_shutdown_flushes_the_queue_then_records_the_stop(tmp_path, monkeypatch):
    import activity_recorder

    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    monkeypatch.setattr(install_store, "database_path", lambda *a, **k: target)
    monkeypatch.setattr(install_store, "_recorder", activity_recorder.ActivityRecorder(
        lambda event_type, details: install_store.append_activity(event_type, details, path=target)))
    install_store.record_event("cast_stop", {"reason": "user"})

    install_store.note_shutdown()

    rows = install_store.recent_activity(path=target, limit=5)
    assert rows[0]["event_type"] == "application_stop"           # newest first
    assert rows[0]["details"] == {}
    assert any(row["event_type"] == "cast_stop" for row in rows)  # queue flushed first


def test_note_shutdown_is_a_noop_without_an_initialized_store(tmp_path, monkeypatch):
    target = tmp_path / "absent.sqlite3"
    monkeypatch.setattr(install_store, "database_path", lambda *a, **k: target)
    install_store.note_shutdown()
    assert not target.exists()


def test_note_shutdown_never_raises_when_the_store_is_down(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(install_store, "flush_activity", boom)
    install_store.note_shutdown()                                 # must not raise



def test_repeated_activation_retries_do_not_duplicate_the_committed_event(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    for _ in range(3):
        install_store.record_successful_activation(
            path=target, app_version="2.3.99", build_revision="b" * 40, channel="develop")
    events = [row["event_type"] for row in install_store.recent_activity(path=target, limit=10)]
    assert events.count("activation_success") == 1


def test_a_new_committed_revision_records_another_activation_event(tmp_path):
    target = tmp_path / "install.sqlite3"
    install_store.initialize(target)
    install_store.record_successful_activation(path=target, build_revision="a" * 40)
    install_store.record_successful_activation(path=target, build_revision="b" * 40)
    events = [row["event_type"] for row in install_store.recent_activity(path=target, limit=10)]
    assert events.count("activation_success") == 2


def test_fake_time_ages_out_and_keeps_order_across_a_restart(tmp_path, monkeypatch):
    """#822: retention is by age, order is newest-first, and a restart preserves both."""
    target = tmp_path / "install.sqlite3"
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(install_store.time, "time", lambda: clock["now"])

    install_store.initialize(target)
    install_store.append_activity("old", {"n": 1}, path=target)
    clock["now"] += install_store.ACTIVITY_MAX_AGE_S - 10
    install_store.append_activity("edge", {"n": 2}, path=target)

    # A launch after the retention window: the aged row is pruned, the rest survive.
    clock["now"] += 20
    install_store.initialize(target)
    install_store.append_activity("fresh", {"n": 3}, path=target)

    events = [row["event_type"] for row in install_store.recent_activity(path=target, limit=10)]
    assert "old" not in events                       # past the 30-day window
    assert "edge" in events and "fresh" in events
    assert events[0] == "fresh"                      # newest first after the restart


@pytest.mark.skipif(os.name == "nt", reason="the root half needs POSIX os.name; SYSTEM half is covered by the Windows path itself")
def test_privileged_owner_detects_root_and_windows_system(monkeypatch):
    """#820: a machine-wide install runs as root or SYSTEM, never as the user."""
    monkeypatch.setattr(install_store.os, "geteuid", lambda: 1000, raising=False)
    assert install_store._privileged_owner() is None
    monkeypatch.setattr(install_store.os, "geteuid", lambda: 0, raising=False)
    assert install_store._privileged_owner() == "root"

    monkeypatch.setattr(install_store.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "SYSTEM")
    assert install_store._privileged_owner() == "SYSTEM"
    monkeypatch.setenv("USERNAME", "alice")
    assert install_store._privileged_owner() is None


def test_default_store_refuses_to_write_as_root(tmp_path, monkeypatch):
    """#820: never leave a user's database owned by a privileged account."""
    target = tmp_path / "state" / "install.sqlite3"
    monkeypatch.setattr(install_store, "database_path", lambda *_a, **_k: target)
    monkeypatch.setattr(install_store, "_privileged_owner", lambda: "root")
    monkeypatch.delenv(install_store.PRIVILEGED_OVERRIDE_ENV, raising=False)

    with pytest.raises(RuntimeError, match="as root"):
        install_store.initialize()
    with pytest.raises(RuntimeError, match="as root"):
        install_store.append_activity("cast_start", {"reason": "user"})
    assert not target.exists() and not target.parent.exists()  # nothing was created


def test_privileged_override_allows_the_default_path(tmp_path, monkeypatch):
    target = tmp_path / "install.sqlite3"
    monkeypatch.setattr(install_store, "database_path", lambda *_a, **_k: target)
    monkeypatch.setattr(install_store, "_privileged_owner", lambda: "root")
    monkeypatch.setenv(install_store.PRIVILEGED_OVERRIDE_ENV, "1")
    assert install_store.initialize()["install_id"]


def test_explicit_path_ignores_the_privileged_owner(tmp_path, monkeypatch):
    """An explicit path is the caller's decision, so tests and installers are unaffected."""
    monkeypatch.setattr(install_store, "_privileged_owner", lambda: "SYSTEM")
    assert install_store.initialize(tmp_path / "install.sqlite3")["install_id"]

def test_activity_rollover_keeps_newest_time_and_id_despite_clock_rollback(tmp_path, monkeypatch):
    target = tmp_path / "install.sqlite3"
    monkeypatch.setattr(install_store, "ACTIVITY_LIMIT", 3)
    now = [1000.0]
    monkeypatch.setattr(install_store.time, "time", lambda: now[0])
    install_store.initialize(target, record_start=False)
    for i, stamp in enumerate([1000.0, 1002.0, 1002.0, 999.0, 1002.0, 1001.0]):
        now[0] = stamp
        install_store.append_activity("cast_start", {"duration_ms": i}, path=target)
    rows = install_store.recent_activity(path=target, limit=3)
    assert [row["details"]["duration_ms"] for row in rows] == [4, 2, 1]
    assert install_store.activity_summary(path=target)["total"] == 3
