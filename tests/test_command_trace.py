"""Command correlation without GTK, LAN, media or real receiver calls."""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time

import pytest

import command_trace


def test_opaque_identifier_and_privacy_scrubbed_export():
    title = "/home/private/Movies/secret-title.mkv"
    with command_trace.scope("portal", "play_pause", command_id=title,
                             client_id="guest.email") as rec:
        assert re.fullmatch(r"[0-9a-f]{24}", rec.id)
        assert command_trace.current_id() == rec.id
        command_trace.stage("fenced")
        command_trace.stage("receiver_failed", code=502)
    assert command_trace.current_id() is None
    data = next(x for x in command_trace.recent() if x["id"] == rec.id)
    assert data["source"] == "portal" and data["action"] == "play_pause"
    assert [s["stage"] for s in data["stages"]] == [
        "received", "fenced", "receiver_failed", "completed",
    ]
    assert data["stages"][2]["code"] == 502
    assert "secret-title" not in str(data) and "guest.email" not in str(data)


def test_same_command_id_is_one_trace_and_bad_stage_is_rejected():
    with command_trace.scope("portal", "stop", command_id="duplicate",
                             client_id="same") as first:
        command_trace.stage("unknown_stage")
        command_trace.stage("dispatched")
    with command_trace.scope("portal", "stop", command_id="duplicate",
                             client_id="same") as second:
        command_trace.stage("receiver_ack")
    assert first is second
    events = [v["stage"] for v in command_trace.recent()[-1]["stages"]]
    assert "replayed" in events and "unknown_stage" not in events


def test_nested_scopes_and_cross_thread_propagation():
    with command_trace.scope("cli", "seek") as current:
        def task():
            assert command_trace.current_id() == current.id
            with command_trace.scope("desktop", "play_pause"):
                command_trace.stage("receiver_call")
            return command_trace.current_id()
        wrapped = command_trace.propagate(task)
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert pool.submit(wrapped).result(timeout=2) == current.id
            assert pool.submit(wrapped).result(timeout=2) == current.id
    assert command_trace.current_id() is None
    assert any(e["stage"] == "receiver_call"
               for e in command_trace.recent()[-1]["stages"])


def test_failures_capture_status_but_never_exception_text():
    class Failure(RuntimeError):
        status = 409

    with command_trace.scope("cli", "resume") as record:
        try:
            raise Failure("/private/secret")
        except Failure as err:
            command_trace.stage("rejected", code=err.status)
    assert record.id
    assert "/private/secret" not in str(command_trace.recent())
    assert any(e.get("code") == 409 for e in command_trace.recent()[-1]["stages"])


def test_stage_memory_bounded_and_export_detached():
    with command_trace.scope("desktop", "seek") as record:
        for _ in range(command_trace.MAX_STAGES + 12):
            command_trace.stage("dispatched")
    assert len(record.stages) <= command_trace.MAX_STAGES
    saved = command_trace.recent(999)
    assert len(saved) <= command_trace.MAX_EXPORT
    saved[-1]["stages"][0]["stage"] = "corrupted"
    assert command_trace.recent()[-1]["stages"][0]["stage"] != "corrupted"
    assert command_trace.recent(-1) == []


def test_traced_desktop_handler_and_portal_reuse():
    @command_trace.traced("desktop", "stop")
    def stop():
        command_trace.stage("dispatched")
        return command_trace.current_id()

    local = stop()
    assert local and command_trace.current_id() is None
    with command_trace.scope("portal", "stop", command_id="req22",
                             client_id="guest22") as trace:
        assert stop() == trace.id
        command_trace.stage("receiver_call")
    assert trace.id != local


def test_receiver_mutation_invalidates_only_older_status_reads():
    started = time.monotonic()
    command_trace.begin_receiver_mutation("TV")
    assert command_trace.receiver_mutation_after("TV", started)
    assert not command_trace.receiver_mutation_after("Other", started)
    assert not command_trace.receiver_mutation_after("TV", time.monotonic())


@pytest.fixture
def empty_ring():
    saved = list(command_trace._RECORDS.items())
    command_trace._RECORDS.clear()
    yield
    command_trace._RECORDS.clear()
    command_trace._RECORDS.update(saved)


def _row(record):
    return next(row for row in command_trace.recent() if row["id"] == record.id)


def test_export_says_who_what_when_and_outcome_without_identities(empty_ring):
    before = int(time.time())
    with command_trace.scope("portal", "seek", command_id="c1",
                             client_id="guest@192.168.1.20") as record:
        pass
    row = _row(record)
    assert set(row) == {"id", "started_at", "source", "action", "outcome", "stages"}
    assert (row["source"], row["action"], row["outcome"]) == ("portal", "seek", "completed")
    assert before <= row["started_at"] <= int(time.time())
    assert "192.168.1.20" not in str(row) and "guest" not in str(row)


def test_outcome_reports_failures_confirmation_and_only_the_latest_attempt(empty_ring):
    with pytest.raises(PermissionError):
        with command_trace.scope("portal", "play", command_id="retry", client_id="g") as record:
            raise PermissionError("token=SECRET /home/alice/film.mkv")
    assert _row(record)["outcome"] == "rejected"
    assert "SECRET" not in str(command_trace.recent()) and "alice" not in str(command_trace.recent())
    # The same command retried and confirmed must not keep reporting the old rejection.
    with command_trace.scope("portal", "play", command_id="retry", client_id="g") as again:
        command_trace.stage("receiver_ack")
        command_trace.stage("unconfirmed")
        command_trace.stage("receiver_confirmed")
    assert again is record and _row(record)["outcome"] == "confirmed"
    with command_trace.scope("cli", "stop") as failed:
        command_trace.stage("receiver_failed", code=502)
    assert _row(failed)["outcome"] == "failed"
    with command_trace.scope("cli", "pause") as unconfirmed:
        command_trace.stage("unconfirmed")
    assert _row(unconfirmed)["outcome"] == "unconfirmed"
    with command_trace.scope("cli", "stop") as unobserved:
        command_trace.stage("unobserved")
    assert _row(unobserved)["outcome"] == "unobserved"
    with command_trace.scope("cli", "pause") as running:
        assert _row(running)["outcome"] == "pending"


def test_ring_and_export_are_bounded_and_unsafe_labels_never_stored(empty_ring):
    for index in range(command_trace.MAX_TRACES + 20):
        with command_trace.scope("/home/alice/secret.mkv", f"token={index}&ip=10.0.0.7"):
            for _ in range(command_trace.MAX_STAGES + 5):
                command_trace.stage("dispatched")
    assert len(command_trace._RECORDS) == command_trace.MAX_TRACES
    rows = command_trace.recent(10_000)
    assert len(rows) == command_trace.MAX_EXPORT
    assert all(len(row["stages"]) <= command_trace.MAX_STAGES for row in rows)
    assert {(row["source"], row["action"]) for row in rows} == {("other", "other")}
    text = json.dumps(rows)
    assert "alice" not in text and "10.0.0.7" not in text and "token" not in text
    # The fullest possible export leaves most of the capped bundle for everything else.
    import diagnostics
    assert len(text.encode("utf-8")) < diagnostics.MAX_BUNDLE_BYTES // 4


def test_recording_failure_never_changes_the_command_result(empty_ring, monkeypatch):
    class Broken(list):
        def append(self, _event):
            raise MemoryError("ring unavailable")

    def no_ring(*_args):
        raise RuntimeError("ring unavailable")

    monkeypatch.setattr(command_trace, "_open", no_ring)
    with command_trace.scope("portal", "stop") as record:
        record.stages = Broken()
        command_trace.stage("dispatched")
        result = "stopped"
    assert result == "stopped" and command_trace.recent() == []
    # The command's own failure still reaches its caller unchanged.
    with pytest.raises(ValueError, match="bad seek"):
        with command_trace.scope("portal", "seek") as record:
            record.stages = Broken()
            raise ValueError("bad seek")
    assert command_trace.current_id() is None


def test_upload_lane_stages_are_recorded_and_exported():
    with command_trace.scope("portal", "upload_create"):
        command_trace.stage("upload_lane_busy")
    stages = [e["stage"] for e in command_trace.recent()[-1]["stages"]]
    assert "upload_lane_busy" in stages and "other" not in stages
