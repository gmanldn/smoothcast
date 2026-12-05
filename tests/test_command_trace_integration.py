"""End-to-end trace coverage on fake receivers; never start GTK or control a TV."""
from pathlib import Path
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest import mock

import pytest

import async_jobs
import castctl
import command_trace
import diagnostics
import error_log
import portal_commands

ROOT = Path(__file__).resolve().parents[1]


def test_receiver_rejection_has_one_correlated_trace_with_every_failure_stage():
    fence = portal_commands.CommandFence()
    session, revision, _ = fence.snapshot()

    def toggle():
        ok, _response = castctl.command("Private receiver name", "pause")
        assert not ok
        raise portal_commands.CommandError(502, "Receiver refused the action")

    controller = SimpleNamespace(
        _closing=False, busy=False, _device=lambda: "Receiver",
        device_state="PLAYING", session=SimpleNamespace(state=object()), external=False,
        _preview_path=None, toggle_play=toggle,
    )
    env = portal_commands.MutationEnvelope(
        client_id="guest-device", command_id="trace-command-1",
        expected_session_id=session, expected_revision=revision,
        action="play_pause", payload={},
    )
    dispatcher = portal_commands.CommandDispatcher(
        lambda envelope: portal_commands.run_mutation(controller, fence, envelope),
        fence=fence,
    )
    fake_backend = mock.Mock()
    fake_backend.command.return_value = (False, "Internal receiver detail")
    try:
        with mock.patch.object(castctl, "_backend", fake_backend):
            with pytest.raises(portal_commands.CommandError) as exc:
                dispatcher.execute(env)
        assert exc.value.status == 502
    finally:
        dispatcher.close()
    match = [row for row in command_trace.recent() if row["action"] == "play_pause"]
    assert match
    trace = match[-1]
    stages = [event["stage"] for event in trace["stages"]]
    for expected in ("received", "fenced", "dispatched", "receiver_call",
                     "receiver_failed", "rejected", "completed"):
        assert expected in stages, (expected, stages)
    assert any(e.get("code") == 502 for e in trace["stages"])
    assert "Private receiver name" not in str(trace)
    assert "Internal receiver detail" not in str(trace)
    fake_backend.command.assert_called_once_with("Private receiver name", "pause", timeout=12)


def test_worker_queued_under_command_keeps_trace_on_result_callback():
    callbacks = Queue()
    domain = async_jobs.WorkDomains(lambda cb: callbacks.put(cb),
                                    limits={"transport": (1, 2)})
    result = []
    finished = Event()
    try:
        with command_trace.scope("desktop", "seek") as record:
            def work():
                command_trace.stage("receiver_call")
                return command_trace.current_id()

            def done(value):
                result.append((command_trace.current_id(), value))
                finished.set()

            assert domain.submit(work, done=done, domain="transport")
        callback = callbacks.get(timeout=2)
        callback()
        assert finished.wait(timeout=2)
        assert result == [(record.id, record.id)]
        assert any(e["stage"] == "worker_queued"
                   for e in command_trace.recent()[-1]["stages"])
    finally:
        domain.shutdown()


def test_error_log_and_support_bundle_include_only_opaque_ids(tmp_path):
    with command_trace.scope("cli", "stop") as record:
        log = error_log.ErrorLog(tmp_path / "errors.log")
        log.add("Safe receiver failure")
    assert f"[command:{record.id}]" in log.read()[-1]
    with mock.patch.object(diagnostics, "tool_version", return_value="mock tool"):
        payload = diagnostics.collect(error_log=[], server_log=[], activity=[],
                                      config={}, home=str(tmp_path))
    assert "command_traces" in payload
    assert any(row["id"] == record.id for row in payload["command_traces"])
    assert "Private receiver name" not in str(payload["command_traces"])


def test_receiver_confirmation_error_log_and_diagnostics_share_one_command_id(tmp_path):
    backend = mock.Mock()
    backend.command.return_value = (True, "accepted")
    backend.info.return_value = {"player_state": "PAUSED"}
    log = error_log.ErrorLog(tmp_path / "errors.log")
    try:
        with mock.patch.object(castctl, "_backend", backend):
            with command_trace.scope("cli", "pause") as record:
                assert castctl.pause("Private receiver name")[0]
                assert castctl.info("Private receiver name")["player_state"] == "PAUSED"
                log.add("Playback change confirmed")

        trace = next(row for row in command_trace.recent() if row["id"] == record.id)
        assert any(event["stage"] == "receiver_confirmed" for event in trace["stages"])
        assert f"[command:{record.id}]" in log.read()[-1]
        payload = diagnostics.collect(error_log=log.read(), server_log=[], activity=[],
                                      config={}, home=str(tmp_path))
        bundled = next(row for row in payload["command_traces"] if row["id"] == record.id)
        assert any(event["stage"] == "receiver_confirmed" for event in bundled["stages"])
        serialized = str((log.read()[-1], bundled))
        assert "Private receiver name" not in serialized
    finally:
        command_trace.clear_receiver_expectation("Private receiver name")


def test_cross_context_wiring_and_desktop_handler_boundaries_are_explicit():
    files = {name: (ROOT / "src" / name).read_text(encoding="utf-8")
             for name in ("portal_dispatch.py", "async_jobs.py", "cast_session.py",
                          "sc_core_steps.py", "cli_control.py", "control_api.py")}
    # The portal's GTK-marshalling dispatch moved out of cast_portal.py (#700);
    # trace propagation must travel with it across the portal boundary.
    assert "command_trace.propagate(run)" in files["portal_dispatch.py"]
    assert "command_trace.propagate(work)" in files["async_jobs.py"]
    assert '@command_trace.traced("desktop", "stop")' in files["cast_session.py"]
    assert '@command_trace.traced("desktop", "play_pause")' in files["cast_session.py"]
    assert '@command_trace.traced("desktop", "seek")' in files["cast_session.py"]
    # Audio controls now belong to the daemon; exercise the real owner boundary below.
    assert 'command_trace.scope("cli", args.command)' in files["cli_control.py"]
    assert 'command_trace.scope("control_api", command)' in files["control_api.py"]
    assert 'command_trace.scope("control_api", command)' in files["sc_core_steps.py"]



@pytest.mark.parametrize(("action", "value", "expected"), [
    ("mute", True, True),
    ("volume", 42, 0.42),
])
def test_headless_audio_crosses_owner_scheduler_with_same_trace(action, value, expected):
    import headless_owner
    import headless_portal
    import portal_dispatch

    calls = []

    class Receiver:
        name = "Private receiver name"

        def set_volume(self, level):
            calls.append(("volume", level, command_trace.current_id()))
            return True

        def set_muted(self, muted):
            calls.append(("mute", muted, command_trace.current_id()))
            return True

    host = headless_portal.HeadlessPortalHost(
        headless_owner.HeadlessOwner(port=Receiver()), cfg={}, save=lambda cfg: None)
    scheduler = portal_dispatch.BoundedOwnerScheduler()
    try:
        dispatch = host.dispatch(scheduler)
        with command_trace.scope("portal", action) as trace:
            command_trace.stage("dispatched")
            assert dispatch(action, {"value": value})
        assert calls == [(action, expected, trace.id)]
        row = next(row for row in command_trace.recent() if row["id"] == trace.id)
        assert row["source"] == "portal" and row["action"] == action
        assert {"received", "dispatched", "completed"}.issubset(
            {event["stage"] for event in row["stages"]})
        assert "Private receiver name" not in str(row)
    finally:
        scheduler.shutdown()



def test_legacy_queue_request_and_replay_share_one_privacy_safe_trace():
    import portal

    calls = []
    def dispatch(action, payload):
        calls.append(action)
        return "Queued"

    server = portal._PortalHTTPServer(
        ("127.0.0.1", 0), "234567", dispatch,
    )
    try:
        participant = server.room.join("Guest")
        body = {"action": "queue_clear", "queue_revision": 0,
                "queue_command_id": "opaque-command-7"}
        existing_ids = {row["id"] for row in command_trace.recent()}
        assert server.execute_queue_command(participant.id, body) == (202, "Queued")
        assert server.execute_queue_command(participant.id, body) == (202, "Queued")
        altered = {**body, "queue_revision": 1}
        assert server.execute_queue_command(participant.id, altered)[0] == 409
        assert calls == ["queue_clear"]
        rows = [row for row in command_trace.recent()
                if row["id"] not in existing_ids
                and row["action"] == "queue_clear" and row["source"] == "portal"]
        assert len(rows) == 1
        stages = [entry["stage"] for entry in rows[0]["stages"]]
        assert "received" in stages and "dispatched" in stages
        assert "replayed" in stages and "rejected" in stages
        assert all(participant.id not in str(row) for row in rows)
    finally:
        server.server_close()


def test_legacy_room_actions_inherit_trace_on_host_dispatch():
    import portal

    server = portal._PortalHTTPServer(("127.0.0.1", 0), "234567", lambda action, payload: "ok")
    try:
        participant = server.room.join("Guest")
        existing = {row["id"] for row in command_trace.recent()}
        for index, action in enumerate(("queue_vote", None)):
            body = {"queue_revision": 0, "queue_command_id": f"legacy-{index}"}
            if action:
                body["action"] = action
            assert server.execute_queue_command(participant.id, body)[0] == 202
        seen = {(row["source"], row["action"]) for row in command_trace.recent()
                if row["id"] not in existing}
        assert ("portal", "queue_vote") in seen and ("portal", "queue") in seen
    finally:
        server.server_close()


def test_worker_failure_log_carries_original_command_trace_id():
    failures = []
    callbacks = Queue()
    domain = async_jobs.WorkDomains(
        lambda callback: callbacks.put(callback),
        on_error=lambda message, *, exc_info=False: failures.append(message),
        limits={"transport": (1, 2)},
    )
    try:
        with command_trace.scope("desktop", "play_pause") as trace:
            def work():
                raise OSError("Private filename should not appear")

            assert domain.submit(work, failed=lambda _message: None,
                                 domain="transport")
        callbacks.get(timeout=2)()
        assert any(f"[command:{trace.id}]" in item for item in failures)
        assert any("[code:internal.unexpected]" in item for item in failures)
        assert not any("Private filename" in item for item in failures)
    finally:
        domain.shutdown()
