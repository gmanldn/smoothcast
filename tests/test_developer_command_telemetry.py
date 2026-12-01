"""Enrolled command timing: local persistence, privacy and legacy ring migration."""
import importlib.util
import json
from pathlib import Path

import activity_recorder
import command_trace
import developer_command_telemetry as telemetry
import version


def test_enrolled_command_snapshot_roundtrip(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    monkeypatch.setattr(version, "RUNNING_REVISION", "b" * 40)
    monkeypatch.setattr(command_trace, "_RECORDS", command_trace.OrderedDict())
    with command_trace.scope("private_source", "private_action") as trace:
        command_trace.stage("receiver_ack")
    telemetry.persist(db)
    assert not db.with_name(telemetry.NAME).exists()
    db.with_name("developer-telemetry.enabled").touch()
    telemetry.persist(db)
    now = int(telemetry.time.time())
    value = telemetry.read(db, now)
    assert value["build_sha"] == "b" * 40
    assert value["traces"][0]["id"] == trace.id
    assert [e["stage"] for e in value["traces"][0]["stages"]] == [
        "received", "receiver_ack", "completed"]
    assert "private_source" not in json.dumps(value)
    assert "private_action" not in json.dumps(value)
    assert telemetry.read(db, now + 130) is None
    db.with_name("developer-telemetry.enabled").unlink()
    assert telemetry.read(db, now) is None


def test_validation_rejects_unknown_fields_and_duplicate_ids():
    trace = {"id": "a" * 24, "started_at": 100,
             "stages": [{"stage": "received", "elapsed_ms": 0}]}
    value = {"observed_at": 100, "build_sha": "b" * 40, "traces": [trace]}
    assert telemetry.valid(value, 100)
    assert not telemetry.valid(dict(value, traces=[trace, trace]), 100)
    assert not telemetry.valid(dict(value, traces=[dict(trace, path="/private")]), 100)
    assert not telemetry.valid(dict(value, traces=[dict(trace, stages=[
        {"stage": "received", "elapsed_ms": True}])]), 100)
    assert not telemetry.valid(dict(value, traces=[dict(trace, stages=[
        {"stage": "received", "elapsed_ms": 0, "reason": "private"}])]), 100)


def test_existing_worker_samples_without_additional_thread():
    seen = []
    started = {}

    class Scope:
        def wait(self, _interval):
            return True

    class Runtime:
        def scope(self):
            return Scope()

        def spawn_daemon(self, name, scope, fn):
            started[name] = (scope, fn)

    recorder = activity_recorder.start(lambda *_: seen.append("event"),
        runtime=Runtime(), after_drain=lambda: seen.append("sample"))
    recorder.record("test")
    assert seen == []
    scope, loop = started["activity-recorder"]
    loop(scope)
    assert seen == ["event", "sample"]
    assert len(started) == 1


def test_publisher_accepts_legacy_and_new_snapshots():
    spec = importlib.util.spec_from_file_location("publish_telemetry",
        Path(__file__).resolve().parents[1] / "scripts/publish_telemetry.py")
    publisher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(publisher)
    old = {"observed_at": 100, "build_sha": "a" * 40, "activity": {}, "errors": {}}
    command = {"observed_at": 101, "build_sha": "b" * 40, "traces": []}
    entry = dict(old, observed_at=101, command_timing=command)
    ring = publisher.advance({"schema": 1, "snapshots": [old]}, entry)
    assert ring["snapshots"] == [old, entry]
    assert publisher.valid_snapshot(entry)
    assert not publisher.valid_snapshot(dict(entry, command_timing=dict(command, hostname="private")))
