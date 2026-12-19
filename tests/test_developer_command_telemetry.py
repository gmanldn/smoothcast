"""Enrolled command timing: local persistence, privacy and legacy ring migration."""
import importlib.util
import json
from pathlib import Path

import activity_recorder
import command_trace
import developer_command_telemetry as telemetry
import version


def test_install_correlation_is_stable_opaque_and_enrollment_gated(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    calls = []

    def metadata(path):
        calls.append(path)
        return {"install_id": "a-local-install-uuid"}

    monkeypatch.setattr("install_store.metadata", metadata)
    assert telemetry.install_correlation(db) is None
    assert calls == []

    db.with_name("developer-telemetry.enabled").touch()
    value = telemetry.install_correlation(db)
    assert value == telemetry.install_correlation(db)
    assert len(value) == 32 and all(char in "0123456789abcdef" for char in value)
    assert value != "a-local-install-uuid"
    assert "a-local-install-uuid" not in json.dumps({"install_correlation": value})
    assert calls == [db, db]


def test_install_correlation_missing_metadata_fails_closed(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    db.with_name("developer-telemetry.enabled").touch()
    monkeypatch.setattr("install_store.metadata", lambda _path: {})
    assert telemetry.install_correlation(db) is None

    def unavailable(_path):
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr("install_store.metadata", unavailable)
    assert telemetry.install_correlation(db) is None


def test_install_correlation_uses_existing_per_install_uuid(tmp_path):
    import hashlib
    import install_store

    db = tmp_path / "install-state.sqlite3"
    install_store.initialize(db)
    db.with_name("developer-telemetry.enabled").touch()
    install_id = install_store.metadata(db)["install_id"]

    correlation = telemetry.install_correlation(db)
    expected = hashlib.sha256(
        telemetry.CORRELATION_NAMESPACE + install_id.encode("utf-8")).hexdigest()[:32]
    assert correlation == expected
    assert correlation != install_id


def test_enrolled_command_snapshot_roundtrip(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    monkeypatch.setattr(version, "RUNNING_REVISION", "b" * 40)
    monkeypatch.setattr(command_trace, "_RECORDS", command_trace.OrderedDict())
    with command_trace.scope("portal", "queue_add_key") as trace:
        command_trace.stage("receiver_ack")
    telemetry.persist(db)
    assert not db.with_name(telemetry.NAME).exists()
    db.with_name("developer-telemetry.enabled").touch()
    telemetry.persist(db)
    now = int(telemetry.time.time())
    value = telemetry.read(db, now)
    assert value["build_sha"] == "b" * 40
    assert value["traces"][0]["id"] == trace.id
    assert value["traces"][0]["source"] == "portal"
    assert value["traces"][0]["action"] == "queue_add_key"
    assert [e["stage"] for e in value["traces"][0]["stages"]] == [
        "received", "receiver_ack", "completed"]
    assert "portal" in json.dumps(value)
    assert "queue_add_key" in json.dumps(value)
    assert telemetry.read(db, now + 130) is None
    db.with_name("developer-telemetry.enabled").unlink()
    assert telemetry.read(db, now) is None


def test_enrolled_command_labels_are_allowlisted(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    monkeypatch.setattr(command_trace, "_RECORDS", command_trace.OrderedDict())
    with command_trace.scope("customer_room_123", "custom_action_secret"):
        command_trace.stage("receiver_failed", code=502)
    db.with_name("developer-telemetry.enabled").touch()
    telemetry.persist(db)
    now = int(telemetry.time.time())
    trace = telemetry.read(db, now)["traces"][0]
    assert trace["source"] == "other"
    assert trace["action"] == "other"
    assert "customer_room_123" not in json.dumps(trace)
    assert "custom_action_secret" not in json.dumps(trace)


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
    labeled = dict(trace, source="portal", action="queue_add_key")
    assert telemetry.valid(dict(value, traces=[labeled]), 100)
    assert not telemetry.valid(dict(value, traces=[dict(labeled, source="room_abc")]), 100)
    assert not telemetry.valid(dict(value, traces=[dict(labeled, action="secret_action")]), 100)
    assert not telemetry.valid(dict(value, traces=[dict(labeled, source=[])]), 100)
    assert not telemetry.valid(dict(value, traces=[dict(labeled, action={})]), 100)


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


def test_read_rejects_hostile_documents(tmp_path):
    import json as _json
    import developer_command_telemetry as dct
    db = tmp_path / "smoothcast.db"
    (tmp_path / "developer-telemetry.enabled").write_text("")
    path = tmp_path / dct.NAME
    sha = "a" * 40
    now = 1_000_000
    good = {"_schema": 1, "observed_at": now, "build_sha": sha, "traces": []}
    hostile = [
        b"[" * 100000, b"\xff\xfe", b"{", b"NaN", b'{"_schema": true}',
        _json.dumps({**good, "observed_at": float(now)}).encode(),
        _json.dumps({**good, "observed_at": True}).encode(),
        _json.dumps({**good, "observed_at": 10**400}).encode(),
        _json.dumps({**good, "traces": [None]}).encode(),
        _json.dumps({**good, "traces": [{"id": ["x"], "started_at": now, "stages": [{"stage": [], "elapsed_ms": 1}]}]}).encode(),
        b" " * (dct.MAX_BYTES + 1),
    ]
    for raw in hostile:
        path.write_bytes(raw)
        assert dct.read(db, now) is None, raw[:40]
    path.write_bytes(_json.dumps(good).encode())
    assert dct.read(db, now) == {k: v for k, v in good.items() if k != "_schema"}


def _enrolled_db(tmp_path, monkeypatch):
    db = tmp_path / "install-state.sqlite3"
    monkeypatch.setattr(version, "RUNNING_REVISION", "b" * 40)
    monkeypatch.setattr(command_trace, "_RECORDS", command_trace.OrderedDict())
    db.with_name("developer-telemetry.enabled").touch()
    return db


def test_cast_preflight_stages_never_black_out_the_snapshot(tmp_path, monkeypatch):
    """A cast that reaches preflight must not stop every later telemetry write.

    The recorder knows four preflight stages the wire contract does not. One
    such trace used to fail whole-snapshot validation, so nothing was written
    while it stayed among the newest traces; the file went stale and the
    enrolled publisher then withheld control timing and error counts too.
    """
    db = _enrolled_db(tmp_path, monkeypatch)
    with command_trace.scope("portal", "queue_remove") as before:
        pass
    with command_trace.scope("desktop", "cast") as cast:
        for name in ("preflight_started", "subtitle_scanned", "media_probed", "encoder_ready"):
            command_trace.stage(name)
        command_trace.stage("fenced")
        command_trace.stage("dispatched")
        command_trace.stage("receiver_ack")
    assert {e["stage"] for e in cast.stages} > telemetry.STAGES & {e["stage"] for e in cast.stages}
    telemetry.persist(db)
    value = telemetry.read(db, int(telemetry.time.time()))
    assert value is not None, "one cast silenced the whole snapshot"
    by_id = {trace["id"]: trace for trace in value["traces"]}
    assert set(by_id) == {before.id, cast.id}
    assert [e["stage"] for e in by_id[cast.id]["stages"]] == [
        "received", "fenced", "dispatched", "receiver_ack", "completed"]
    # Elapsed times of the stages that remain are untouched by the projection.
    kept = {e["stage"]: e["elapsed_ms"] for e in cast.stages}
    assert all(kept[e["stage"]] == e["elapsed_ms"] for e in by_id[cast.id]["stages"])


def test_every_recorder_stage_is_either_exported_or_deliberately_local():
    """Drift guard: a new recorder stage must be classified, never silently fatal."""
    assert telemetry.STAGES <= command_trace._STAGE_NAMES
    assert command_trace._STAGE_NAMES - telemetry.STAGES == telemetry.LOCAL_ONLY_STAGES
    assert not telemetry.LOCAL_ONLY_STAGES & telemetry.STAGES


def test_one_unexportable_trace_does_not_take_the_others_with_it(tmp_path, monkeypatch):
    db = _enrolled_db(tmp_path, monkeypatch)
    with command_trace.scope("portal", "queue_remove") as good:
        pass
    with command_trace.scope("portal", "pause") as bad:
        pass
    bad.stages.append({"stage": "completed", "elapsed_ms": -5})      # cannot be exported
    with command_trace.scope("portal", "pause") as only_local:
        pass
    only_local.stages[:] = [{"stage": "preflight_started", "elapsed_ms": 1}]
    telemetry.persist(db)
    value = telemetry.read(db, int(telemetry.time.time()))
    assert [trace["id"] for trace in value["traces"]] == [good.id]


def test_upload_route_stages_preserve_approved_trace_evidence(tmp_path, monkeypatch):
    db = _enrolled_db(tmp_path, monkeypatch)
    local_stages = ("upload_cast_lane", "upload_queue_requested",
                    "upload_lane_busy", "early_cast_declined")
    expected = {}
    for name in local_stages:
        with command_trace.scope("portal", "play") as trace:
            command_trace.stage(name)
            command_trace.stage("receiver_ack")
        expected[trace.id] = [event for event in trace.stages
                              if event["stage"] != name]
    telemetry.persist(db)
    value = telemetry.read(db, int(telemetry.time.time()))
    assert value is not None
    assert {trace["id"]: trace["stages"] for trace in value["traces"]} == expected
    assert all(name not in json.dumps(value) for name in local_stages)
    assert telemetry.valid(value, value["observed_at"])


def test_export_backfills_valid_traces_after_rejections(tmp_path, monkeypatch):
    db = _enrolled_db(tmp_path, monkeypatch)
    valid_ids = []
    for _ in range(telemetry.MAX_TRACES + 5):
        with command_trace.scope("portal", "pause") as trace:
            command_trace.stage("receiver_ack")
        valid_ids.append(trace.id)
    for index in range(telemetry.MAX_TRACES):
        with command_trace.scope("portal", "pause") as trace:
            command_trace.stage("receiver_ack")
        if index % 2:
            trace.stages[:] = [{"stage": "preflight_started", "elapsed_ms": 1}]
        else:
            trace.stages.append({"stage": "completed", "elapsed_ms": -1})
    telemetry.persist(db)
    value = telemetry.read(db, int(telemetry.time.time()))
    assert value is not None
    assert [trace["id"] for trace in value["traces"]] == valid_ids[-telemetry.MAX_TRACES:]
    assert telemetry.valid(value, value["observed_at"])
