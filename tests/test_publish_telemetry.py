"""Private telemetry ring: offline projection and fake transport only."""
import base64
import importlib.util
import json
import time
from datetime import datetime
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "publish_telemetry", Path(__file__).resolve().parents[1] / "scripts/publish_telemetry.py")
telemetry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(telemetry)


def entry(n):
    return {"observed_at": n, "build_sha": "a" * 40,
            "activity": {"application_start": n}, "errors": {}}


def control_timing(now):
    return {"observed_at": now, "build_sha": "b" * 40, "generation": "c" * 16,
            "bucket_upper_ms": [10, 50, 100, 250],
            "pending": {"urgent": 2, "normal": 3},
            "histograms": {lane: {"counts": [1, 2, 3, 4, 5], "max_ms": 60}
                           for lane in telemetry.CONTROL_TIMING_LANES}}


def test_snapshot_exports_only_fresh_enrolled_control_timing(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    (tmp_path / "developer-telemetry.enabled").touch()
    telemetry.store.Store(tmp_path / "control-timing.json").write(control_timing(1000))
    monkeypatch.setattr(telemetry.time, "time", lambda: 1050)
    monkeypatch.setattr(telemetry.install_store, "activity_summary",
                        lambda **_kw: {"by_type": {"application_start": 3}})
    monkeypatch.setattr(telemetry.error_tail, "read_records", lambda _log: [])
    monkeypatch.setattr(telemetry.version, "RUNNING_REVISION", "d" * 40)

    result = telemetry.snapshot(db=db)
    assert result["build_sha"] == "d" * 40
    assert result["control_timing"] == control_timing(1000)
    assert result["control_timing"]["build_sha"] == "b" * 40

    (tmp_path / "developer-telemetry.enabled").unlink()
    assert telemetry.snapshot(db=db)["control_timing"] is None


def test_snapshot_correlation_is_enrolled_and_separates_installations(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry.time, "time", lambda: 1000)
    monkeypatch.setattr(telemetry.install_store, "activity_summary",
                        lambda **_kw: {"by_type": {}})
    monkeypatch.setattr(telemetry.error_tail, "read_records", lambda _log: [])
    monkeypatch.setattr(telemetry.version, "RUNNING_REVISION", "d" * 40)
    monkeypatch.setattr(telemetry.install_store, "metadata",
                        lambda path: {"install_id": path.parent.name})

    first_db = tmp_path / "first" / "install-state.sqlite3"
    second_db = tmp_path / "second" / "install-state.sqlite3"
    first_db.parent.mkdir()
    second_db.parent.mkdir()
    (first_db.with_name("developer-telemetry.enabled")).touch()
    (second_db.with_name("developer-telemetry.enabled")).touch()

    first = telemetry.snapshot(db=first_db)
    assert first["install_correlation"] == telemetry.snapshot(db=first_db)["install_correlation"]
    assert first["install_correlation"] != telemetry.snapshot(db=second_db)["install_correlation"]
    assert "first" not in json.dumps(first) and "second" not in json.dumps(first)

    (first_db.with_name("developer-telemetry.enabled")).unlink()
    assert "install_correlation" not in telemetry.snapshot(db=first_db)


@pytest.mark.parametrize("stamp", [879, 1061])
def test_snapshot_drops_stale_or_future_control_timing(tmp_path, monkeypatch, stamp):
    db = tmp_path / "install-state.sqlite3"
    (tmp_path / "developer-telemetry.enabled").touch()
    telemetry.store.Store(tmp_path / "control-timing.json").write(control_timing(stamp))
    monkeypatch.setattr(telemetry.time, "time", lambda: 1000)
    monkeypatch.setattr(telemetry.install_store, "activity_summary",
                        lambda **_kw: {"by_type": {}})
    monkeypatch.setattr(telemetry.error_tail, "read_records", lambda _log: [])
    assert telemetry.snapshot(db=db)["control_timing"] is None


@pytest.mark.parametrize("revision,expected", [(None, ""), ("a" * 40, "a" * 40), ("not-a-sha", "")])
def test_snapshot_survives_an_unknown_running_revision(tmp_path, monkeypatch, revision, expected):
    """An install without a readable checkout or provenance record has no revision (None)."""
    monkeypatch.setattr(telemetry.version, "RUNNING_REVISION", revision)
    monkeypatch.setattr(telemetry.install_store, "activity_summary",
                        lambda **_kw: {"by_type": {}})
    monkeypatch.setattr(telemetry.error_tail, "read_records", lambda _log: [])
    assert telemetry.snapshot(db=tmp_path / "install-state.sqlite3")["build_sha"] == expected


def test_ring_accepts_legacy_snapshots_and_validates_control_timing():
    old = entry(1)
    assert telemetry.valid_snapshot(old)
    current = dict(old, control_timing=control_timing(1))
    assert telemetry.valid_snapshot(current)
    current["control_timing"]["pending"]["urgent"] = True
    assert not telemetry.valid_snapshot(current)


def test_ring_wrap_and_dedupe():
    ring = {"schema": 1, "snapshots": []}
    for n in range(120):
        ring = telemetry.advance(ring, entry(n))
    assert len(ring["snapshots"]) == 96
    assert ring["snapshots"][0] == entry(24)
    assert telemetry.advance(ring, dict(entry(119), observed_at=200)) == ring
    assert len(telemetry.encode(ring)) <= telemetry.MAX_BYTES


def test_snapshot_uses_loaded_runtime_revision(monkeypatch):
    monkeypatch.setattr(telemetry.install_store, "activity_summary",
                        lambda **_kw: {"by_type": {"application_start": 3}})
    monkeypatch.setattr(telemetry.error_tail, "read_records", lambda _log: [])
    monkeypatch.setattr(telemetry.version, "RUNNING_REVISION", "c" * 40)
    monkeypatch.setattr(telemetry.error_tail, "resolve_build_sha",
                        lambda: "d" * 40)

    assert telemetry.snapshot()["build_sha"] == "c" * 40


def test_reject_unapproved_fields():
    ring = {"schema": 1, "snapshots": []}
    with pytest.raises(ValueError):
        telemetry.advance(ring, dict(entry(1), hostname="private-host"))
    with pytest.raises(ValueError):
        telemetry.advance(ring, dict(entry(1), activity={"secret": 1}))
    assert telemetry.valid_snapshot(dict(entry(1), install_correlation="a" * 32))
    assert not telemetry.valid_snapshot(dict(entry(1), install_correlation="/home/user"))
    assert not telemetry.valid_snapshot(dict(entry(1), install_correlation=[]))


def test_transport_checks_privacy_before_read():
    calls = []

    def request(*args):
        calls.append(args)
        return b'{"private":false,"full_name":"gmanldn/smoothcast-runner"}'

    with pytest.raises(RuntimeError):
        telemetry.publish(entry(1), request)
    assert len(calls) == 1


def test_cas_write_and_conflict():
    calls = []
    raw = b'{"schema":1,"snapshots":[]}'
    responses = [
        {"private": True, "full_name": telemetry.REPO},
        {"sha": "b" * 40, "encoding": "base64", "size": len(raw),
         "content": base64.b64encode(raw).decode()},
    ]

    def request(*args, input_data=None):
        calls.append((args, input_data))
        if len(calls) == 3:
            raise RuntimeError("conflict")
        return json.dumps(responses.pop(0)).encode()

    with pytest.raises(RuntimeError, match="conflict"):
        telemetry.publish(entry(1), request)
    args, body = calls[-1]
    assert args[-2:] == ("--input", "-")
    payload = json.loads(body)
    assert payload["sha"] == "b" * 40
    assert payload["branch"] == "diagnostics"
    assert json.loads(base64.b64decode(payload["content"]))["snapshots"] == [entry(1)]
    assert len(calls) == 3


def test_invalid_entry_never_contacts_network():
    def request(*args, **kwargs):
        pytest.fail("network must not be contacted")

    with pytest.raises(ValueError):
        telemetry.publish(dict(entry(1), private_path="/secret"), request)


@pytest.mark.parametrize("size,content", [
    (True, "e30="), (100, "e30="), (2, "e3!0="),
])
def test_invalid_remote_blob_never_written(size, content):
    calls = []

    def request(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            return json.dumps({"private": True, "full_name": telemetry.REPO}).encode()
        if len(calls) == 2:
            return json.dumps({"sha": "b" * 40, "encoding": "base64",
                               "size": size, "content": content}).encode()
        pytest.fail("invalid remote blob must not be overwritten")

    with pytest.raises((RuntimeError, ValueError)):
        telemetry.publish(entry(1), request)
    assert len(calls) == 2


def _helper(monkeypatch, code):
    import sys
    monkeypatch.setattr(telemetry, "API_COMMAND", [sys.executable, "-c", code])


def test_api_sends_large_request_via_stdin(monkeypatch):
    _helper(monkeypatch, "import sys;d=sys.stdin.buffer.read();sys.stdout.buffer.write(b'ok%d'%len(d))")
    assert telemetry.api("--input", "-", input_data=b"x" * 200_000) == b"ok200000"


def test_api_bounds_noisy_stdout_while_collecting(monkeypatch):
    import time
    _helper(monkeypatch, "import sys\nwhile 1:\n sys.stdout.buffer.write(b'x'*65536);sys.stdout.flush()")
    monkeypatch.setattr(telemetry, "MAX_API_OUTPUT", 1000)
    start = time.monotonic()
    with pytest.raises(RuntimeError, match="private telemetry transport failed"):
        telemetry.api()
    assert time.monotonic() - start < 10


def test_api_bounds_noisy_stderr_without_exposing_it(monkeypatch):
    _helper(monkeypatch, "import sys\nwhile 1:\n sys.stderr.buffer.write(b'SECRET'*10000);sys.stderr.flush()")
    monkeypatch.setattr(telemetry, "MAX_API_OUTPUT", 1000)
    with pytest.raises(RuntimeError) as caught:
        telemetry.api()
    assert "SECRET" not in str(caught.value)


def test_api_times_out_stuck_helper_and_reports_failure_generically(monkeypatch):
    _helper(monkeypatch, "import time;time.sleep(60)")
    with pytest.raises(RuntimeError, match="private telemetry transport failed"):
        telemetry.api(timeout=0.3)


def test_api_rejects_oversized_result_after_exit_and_nonzero_exit(monkeypatch):
    _helper(monkeypatch, "import sys;sys.stdout.write('x'*5000)")
    monkeypatch.setattr(telemetry, "MAX_API_OUTPUT", 1000)
    with pytest.raises(RuntimeError):
        telemetry.api()
    _helper(monkeypatch, "import sys;sys.stderr.write('boom');sys.exit(3)")
    with pytest.raises(RuntimeError) as caught:
        telemetry.api()
    assert "boom" not in str(caught.value)


def test_attempt_cooldown_persists_and_recovers_from_clock_reset(tmp_path):
    path = tmp_path / "attempt.json"
    assert telemetry.reserve_attempt(path, now=1000)
    assert not telemetry.reserve_attempt(path, now=1899)
    assert telemetry.reserve_attempt(path, now=1900)
    assert telemetry.reserve_attempt(path, now=500)
    assert not telemetry.reserve_attempt(path, now=501)


def test_concurrent_attempt_reservation_has_one_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "attempt.json"
    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(lambda _: telemetry.reserve_attempt(path, now=1000),
                                   range(16)))
    assert sum(results) == 1


def test_failed_reservation_never_authorizes_publish(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry.store.Store, "update", lambda *args: False)
    with pytest.raises(RuntimeError, match="state unavailable"):
        telemetry.reserve_attempt(tmp_path / "attempt.json", now=1000)


def test_preview_does_not_reserve_attempt(tmp_path, monkeypatch):
    import sys

    path = tmp_path / "attempt.json"
    monkeypatch.setattr(sys, "argv", ["publish_telemetry", "--preview", "--state", str(path)])
    monkeypatch.setattr(telemetry, "snapshot", lambda *args: entry(1))
    assert telemetry.main() == 0
    assert not path.exists()


def test_rate_limited_run_skips_collection_and_network(tmp_path, monkeypatch):
    import sys

    path = tmp_path / "attempt.json"
    monkeypatch.setattr(telemetry.time, "time", lambda: 1000)
    assert telemetry.reserve_attempt(path)
    monkeypatch.setattr(sys, "argv", ["publish_telemetry", "--publish",
                                     "--db", str(tmp_path / "db"), "--state", str(path)])

    def unexpected(*args):
        pytest.fail("rate limited attempt must not collect or publish")

    monkeypatch.setattr(telemetry, "snapshot", unexpected)
    monkeypatch.setattr(telemetry, "publish", unexpected)
    assert telemetry.main() == 0


def test_explicit_installation_root_selects_stable_database(tmp_path, monkeypatch):
    root = tmp_path / "installed"
    root.mkdir()
    (root / "sc.py").touch()
    db = tmp_path / "private" / "install-state.sqlite3"
    monkeypatch.setattr(telemetry.install_store, "database_path",
                        lambda path: db if path == root else pytest.fail("wrong root"))
    assert telemetry.selected_database(install_root=root) == db


def test_enrollment_and_doctor_distinguish_missing_stale_fresh(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    db.touch()
    monkeypatch.setattr(telemetry.time, "time", lambda: 1000)
    assert telemetry.doctor(db)["control"] == "not_enrolled"
    telemetry.enroll(db)
    assert telemetry.doctor(db)["control"] == "missing"
    path = tmp_path / "control-timing.json"
    telemetry.store.Store(path).write(control_timing(800))
    assert telemetry.doctor(db)["control"] == "stale"
    telemetry.store.Store(path).write(control_timing(990))
    assert telemetry.doctor(db)["control"] == "fresh"
    path.write_text("not JSON", encoding="utf-8")
    assert telemetry.doctor(db)["control"] == "invalid"
    assert telemetry.doctor(db)["command"] == "missing"


def test_fast_interval_reservation_is_shared(tmp_path):
    state = tmp_path / "attempt.json"
    assert telemetry.reserve_attempt(state, now=1000, interval=60)
    assert not telemetry.reserve_attempt(state, now=1059, interval=60)
    assert telemetry.reserve_attempt(state, now=1060, interval=60)
    assert not telemetry.reserve_attempt(state, now=1061)


def test_fast_publish_requires_opt_in_and_samples(tmp_path, monkeypatch):
    import sys

    db = tmp_path / "install-state.sqlite3"
    db.touch()
    monkeypatch.setattr(sys, "argv", ["publish_telemetry", "--publish", "--db",
                                     str(db), "--interval", "60"])
    monkeypatch.setattr(telemetry, "publish", lambda *_: pytest.fail("no network"))
    assert telemetry.main() == 1
    telemetry.enroll(db)
    monkeypatch.setattr(telemetry, "snapshot", lambda *_: entry(1))
    assert telemetry.main() == 2


def test_optional_slow_callback_projection_and_ring_compatibility(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    db.touch()
    telemetry.enroll(db)
    sample = control_timing(1000)
    sample["slow_callbacks"] = {"replication": {
        "count": 2, "wall_ms": 300, "cpu_ms": 80, "max_ms": 200}}
    telemetry.store.Store(tmp_path / "control-timing.json").write(sample)
    assert telemetry._control_timing(db, observed_at=1000) == sample
    old = entry(999)
    new = dict(entry(1000), control_timing=sample)
    ring = telemetry.advance({"schema": 1, "snapshots": [old]}, new)
    assert ring["snapshots"] == [old, new]
    sample["slow_callbacks"]["private-name"] = sample["slow_callbacks"]["replication"]
    assert not telemetry.valid_snapshot(new)
    telemetry.store.Store(tmp_path / "control-timing.json").write(sample)
    assert telemetry._control_timing(db, observed_at=1000) is None


def test_long_running_control_counters_survive_export_and_ring(tmp_path):
    db = tmp_path / "install-state.sqlite3"
    db.touch()
    telemetry.enroll(db)
    sample = control_timing(1000)
    sample["histograms"]["normal_run"]["counts"][0] = 262145
    sample["histograms"]["normal_run"]["counts"][1] = 2**53 - 1
    sample["histograms"]["normal_run"]["max_ms"] = 262145
    path = tmp_path / "control-timing.json"
    telemetry.store.Store(path).write(sample)
    assert telemetry._control_timing(db, observed_at=1000) == sample
    new = dict(entry(1000), control_timing=sample)
    assert telemetry.valid_snapshot(new)
    assert telemetry.advance({"schema": 1, "snapshots": [entry(999)]}, new)["snapshots"][-1] == new
    for invalid in (True, -1, 2**53):
        sample["histograms"]["normal_run"]["counts"][0] = invalid
        telemetry.store.Store(path).write(sample)
        assert telemetry._control_timing(db, observed_at=1000) is None
        assert not telemetry.valid_snapshot(new)
    sample["histograms"]["normal_run"]["counts"][0] = 262145
    sample["pending"]["normal"] = 262145
    assert not telemetry.valid_snapshot(new)


def test_retired_error_code_does_not_poison_historical_ring():
    retired = "app.web_ui_unavailable"
    legacy = dict(entry(1), errors={retired: 8})
    fresh = entry(2)
    assert telemetry.valid_snapshot(legacy, historical=True)
    assert not telemetry.valid_snapshot(legacy)
    assert telemetry.advance({"schema": 1, "snapshots": [legacy]}, fresh)["snapshots"] == [legacy, fresh]
    for invalid in ({"unknown.private_value": 1}, {retired: True}, {retired: -1}):
        bad = dict(legacy, errors=invalid)
        with pytest.raises(ValueError):
            telemetry.advance({"schema": 1, "snapshots": [bad]}, fresh)
    with pytest.raises(ValueError):
        telemetry.advance({"schema": 1, "snapshots": []}, legacy)


def test_enrollment_survives_clean_reinstall_and_managed_generations(tmp_path, monkeypatch):
    import shutil
    import sqlite3

    state = tmp_path / "user-state"
    monkeypatch.setattr(telemetry.install_store.paths, "install_state_dir", lambda: state)
    root = tmp_path / "smoothcast"

    def install_generation(sha):
        release = root / "releases" / sha
        release.mkdir(parents=True)
        (root / "sc.py").touch()
        (release / "sc.py").touch()
        return release

    first = install_generation("a" * 40)
    db = telemetry.selected_database(install_root=root)
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE fixture (value INTEGER)")
        connection.execute("INSERT INTO fixture VALUES (42)")
    connection.close()
    telemetry.enroll(db)
    marker = db.with_name("developer-telemetry.enabled")
    assert telemetry.selected_database(install_root=first) == db
    assert telemetry.developer_command_telemetry.enrolled(db)

    # A full replacement of the application tree is stronger than a normal
    # clean runtime rebuild. No consent/state may live inside that tree.
    shutil.rmtree(root)
    second = install_generation("b" * 40)
    assert telemetry.selected_database(install_root=root) == db
    assert telemetry.selected_database(install_root=second) == db
    assert marker.is_file()
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT value FROM fixture").fetchone() == (42,)
    connection.close()
    assert telemetry.developer_command_telemetry.enrolled(db)

    # Removing the marker is an explicit revocation: even another clean
    # reinstall must never reconstruct it from historical state.
    marker.unlink()
    shutil.rmtree(root)
    third = install_generation("c" * 40)
    assert telemetry.selected_database(install_root=third) == db
    assert not telemetry.developer_command_telemetry.enrolled(db)
    assert not marker.exists()


def test_enrollment_is_not_inherited_by_a_different_root_or_account(tmp_path, monkeypatch):
    state = [tmp_path / "user-one"]
    monkeypatch.setattr(telemetry.install_store.paths, "install_state_dir", lambda: state[0])
    first, second = tmp_path / "smoothcast", tmp_path / "custom"
    for root in (first, second):
        root.mkdir()
        (root / "sc.py").touch()
    db = telemetry.selected_database(install_root=first)
    db.touch()
    telemetry.enroll(db)
    other = telemetry.selected_database(install_root=second)
    assert other != db
    assert not telemetry.developer_command_telemetry.enrolled(other)
    state[0] = tmp_path / "user-two"
    other_account = telemetry.selected_database(install_root=first)
    assert other_account != db
    assert not telemetry.developer_command_telemetry.enrolled(other_account)
    assert telemetry.developer_command_telemetry.enrolled(db)


@pytest.mark.parametrize("admission", [
    {"refused": 0, "compacted": 0},
    {"refused": 262145, "compacted": 2**53 - 1},
])
def test_timer_admission_survives_enrolled_persistence_and_publication(tmp_path, monkeypatch, admission):
    import mesh_cache
    import version

    db = tmp_path / "install-state.sqlite3"
    db.touch()
    telemetry.enroll(db)
    monkeypatch.setattr(telemetry.time, "time", lambda: 1000)
    monkeypatch.setattr(version, "RUNNING_REVISION", "b" * 40)
    sample = control_timing(1000)
    sample["timer_admission"] = admission
    assert mesh_cache.persist_control_timing(lambda: sample, "c" * 16, db_path=db)
    projected = telemetry._control_timing(db, observed_at=1000)
    from sqlite_observe import valid
    assert valid(projected["sqlite_timing"])
    assert {k: v for k, v in projected.items() if k != "sqlite_timing"} == sample
    current = dict(entry(1000), control_timing=projected)
    legacy = dict(entry(999), control_timing=control_timing(999))
    assert telemetry.valid_snapshot(current)
    ring = telemetry.advance({"schema": 1, "snapshots": [legacy]}, current)
    assert json.loads(telemetry.encode(ring))["snapshots"] == [legacy, current]
    assert "timer_admission" not in legacy["control_timing"]


@pytest.mark.parametrize("admission", [
    None, [], {"refused": 1}, {"refused": True, "compacted": 0},
    {"refused": -1, "compacted": 0}, {"refused": 0, "compacted": 2**53},
    {"refused": 1, "compacted": 1, "private": "SECRET"},
    {"refused": "1", "compacted": 0},
])
def test_invalid_timer_admission_never_exported(tmp_path, admission):
    db = tmp_path / "install-state.sqlite3"
    db.touch()
    telemetry.enroll(db)
    sample = control_timing(1000)
    sample["timer_admission"] = admission
    telemetry.store.Store(tmp_path / "control-timing.json").write(sample)
    assert telemetry._control_timing(db, observed_at=1000) is None
    assert not telemetry.valid_snapshot(dict(entry(1000), control_timing=sample))


def _tree(home, name):
    root = home / ".local" / "opt" / name
    root.mkdir(parents=True)
    (root / "sc.py").write_text("")
    return root


def test_standard_root_prefers_lowercase_and_falls_back_to_legacy(tmp_path):
    legacy = _tree(tmp_path, "SmoothCast")
    # Case-insensitive filesystems may report either spelling of the same directory.
    assert telemetry.resolve_install_root(home=tmp_path).samefile(legacy)
    lower = tmp_path / ".local" / "opt" / "smoothcast"
    if not lower.exists():  # case-insensitive filesystems alias both names
        lower = _tree(tmp_path, "smoothcast")
        assert telemetry.resolve_install_root(home=tmp_path).name == "smoothcast"


def test_standard_root_missing_is_an_error(tmp_path):
    with pytest.raises(ValueError):
        telemetry.resolve_install_root(home=tmp_path)


def test_vanished_legacy_unit_root_migrates_but_custom_root_does_not(tmp_path):
    lower = _tree(tmp_path, "smoothcast")
    legacy = tmp_path / ".local" / "opt" / "SmoothCast"
    if not legacy.exists():
        assert telemetry.resolve_install_root(legacy, home=tmp_path) == lower
    with pytest.raises(ValueError):
        telemetry.resolve_install_root(tmp_path / "custom", home=tmp_path)


def test_unit_uses_standard_root_without_private_paths_or_secrets():
    unit = telemetry.render_unit("/usr/bin/python3", "/opt/x/scripts/publish_telemetry.py")
    assert "--standard-root" in unit and "opt/SmoothCast" not in unit
    assert "Restart=on-failure" in unit and "RestartSec=" in unit
    assert "TOKEN" not in unit.upper() and "/home/" not in unit


@pytest.mark.parametrize("slack", [-1, 0, 1])
def test_ring_byte_trim_retains_exact_maximal_suffix_with_linear_encoding(monkeypatch, slack):
    def rich_entry(n):
        traces = [
            {"id": f"{i:024x}", "started_at": n,
             "stages": [{"stage": "received", "elapsed_ms": k} for k in range(24)]}
            for i in range(16)
        ]
        return dict(entry(n), command_timing={
            "observed_at": n, "build_sha": "b" * 40, "traces": traces})

    rows = [rich_entry(n) for n in range(1, 13)]
    original_encode = telemetry.encode
    budget = len(original_encode({"schema": 1, "snapshots": rows[-4:]})) + slack
    monkeypatch.setattr(telemetry, "MAX_BYTES", budget)
    expected = next(rows[i:] for i in range(len(rows))
                    if len(original_encode({"schema": 1, "snapshots": rows[i:]})) <= budget)
    full_encodes, row_encodes = [], []

    def counted(value):
        if "snapshots" in value:
            full_encodes.append(len(value["snapshots"]))
        else:
            row_encodes.append(value["observed_at"])
        return original_encode(value)

    monkeypatch.setattr(telemetry, "encode", counted)
    original_ring = {"schema": 1, "snapshots": rows[:-1]}
    actual = telemetry.advance(original_ring, rows[-1])
    assert actual["snapshots"] == expected
    assert len(original_encode(actual)) <= budget
    assert original_ring["snapshots"] == rows[:-1]
    assert full_encodes == [len(rows)]
    assert row_encodes == [row["observed_at"] for row in rows[:-len(expected)]]


def test_single_oversized_snapshot_still_fails_closed(monkeypatch):
    row = entry(1)
    monkeypatch.setattr(telemetry, "MAX_BYTES",
                        len(telemetry.encode({"schema": 1, "snapshots": [row]})) - 1)
    with pytest.raises(ValueError, match="oversized telemetry snapshot"):
        telemetry.advance({"schema": 1, "snapshots": []}, row)


@pytest.mark.parametrize("jsonl", [False, True])
def test_error_counts_cover_the_same_period_as_activity(tmp_path, monkeypatch, jsonl):
    """A burst older than every retained activity row is not reported beside those counts (#8844)."""
    db = tmp_path / "install-state.sqlite3"
    telemetry.install_store.initialize(db)
    assert telemetry.install_store.append_activity("cast_start", path=db)
    monkeypatch.setattr(telemetry.version, "RUNNING_REVISION", "d" * 40)

    def line(age, code):
        stamp = datetime.fromtimestamp(time.time() - age).isoformat(timespec="seconds")
        message = f"[code:{code}] failed"
        return json.dumps({"ts": stamp, "msg": message}) if jsonl else f"{stamp}  {message}"

    log = tmp_path / "errors.log"
    log.write_text("\n".join([line(3600, "cast.backend_cleanup_failed")] * 3
                             + [line(-1, "cast.backend_failure")]) + "\n")
    assert telemetry.snapshot(db=db, log=log)["errors"] == {"cast.backend_failure": 1}

    # Without activity rows the period falls back to the activity retention age.
    log.write_text(line(31 * 24 * 3600, "cast.backend_cleanup_failed") + "\n"
                   + line(3600, "cast.backend_failure") + "\n")
    missing = tmp_path / "absent.sqlite3"
    assert telemetry.snapshot(db=missing, log=log)["errors"] == {"cast.backend_failure": 1}
