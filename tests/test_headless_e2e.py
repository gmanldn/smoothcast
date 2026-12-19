"""Headless end-to-end qualification of the GTK-free service (#2007, #3046).

Run: ``python3 -m pytest -q tests/test_headless_e2e.py``

``sc.py --core`` starts in a sandbox (isolated HOME/XDG, ``gi`` blocked, free
loopback ports, a fake CASTV2 receiver). Steps that work today are plain
tests. Steps the daemon cannot do yet are ``xfail(strict=True)``: the moment
one starts passing it fails the run, and the marker must be deleted (ratchet).
``test_driver_is_correct_against_in_process_room`` proves the HTTP driver
itself works, so an xfail means "the daemon lacks it", not "the driver is wrong".
"""
from __future__ import annotations

import http.client
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
import local_api_transport  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("headless_http_journey")]

STEP_ERRORS = (AssertionError, OSError, http.client.HTTPException, KeyError)


def ratchet(reason: str):
    return pytest.mark.xfail(strict=True, reason=reason, raises=STEP_ERRORS)


@pytest.fixture(scope="module")
def service():
    sandbox = e2e.Sandbox()
    media = [e2e.tiny_wav(sandbox.media / f"clip{i}.wav", 0.1 + i / 10) for i in range(3)]
    receiver = FakeCastReceiver(port=0)
    receiver.fetch_timeout = 10.0  # Allow slow HLS responses on loaded test hosts (#3347).
    receiver.start()
    proc = sandbox.start_service(receiver.port)
    try:
        ready = e2e.wait_for_socket(sandbox, proc)
        stderr = "" if ready else e2e.stop_process(proc)
        assert ready, f"service did not come up:\n{stderr[-1500:]}"
        yield type("Service", (), {"sandbox": sandbox, "proc": proc, "media": media,
                                   "receiver": receiver,
                                   "client": e2e.PortalClient(sandbox.portal_port)})
    finally:
        e2e.stop_process(proc)
        receiver.stop()
        sandbox.close()


def test_gi_is_blocked_in_the_sandbox(service):
    result = subprocess.run([sys.executable, "-c", "import gi"], env=service.sandbox.env(),
                            capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and "gi is blocked" in result.stderr


def test_service_runs_isolated_without_gi(service):
    assert service.proc.poll() is None
    assert str(service.sandbox.socket_path).startswith(str(service.sandbox.root))
    reply = local_api_transport.request(service.sandbox.socket_path, "status")
    assert reply["ok"] is True and reply["result"]["room"]["queue"]["items"] == []


def test_queue_add_works_over_the_local_api(service):
    reply = local_api_transport.request(service.sandbox.socket_path, "queue.add",
                                        {"media": str(service.media[0])})
    assert reply["ok"] is True and reply["result"]["accepted"] is True
    status = local_api_transport.request(service.sandbox.socket_path, "status")
    assert status["result"]["room"]["queue"]["items"]


def test_step_login(service):
    service.client.login()


def test_step_add_three_media_to_queue(service):
    before = len(service.client.queue_ids())  # the module-scoped daemon already holds the local-socket add
    for path in service.media:
        service.client.upload(path)
    assert len(service.client.queue_ids()) == before + 3


def test_step_play(service):
    first = service.client.queue_ids()[0]
    service.client.play_queue_item(first)
    assert service.client.state()["active"] is True


def test_step_reorder(service):
    before = service.client.queue_ids()
    service.client.queue_edit("queue_move", id=before[-1], position=0)
    assert service.client.queue_ids()[0] == before[-1]


def test_step_remove(service):
    before = service.client.queue_ids()
    service.client.queue_edit("queue_remove", id=before[-1])
    assert service.client.queue_ids() == before[:-1]


def test_step_change_setting(service):
    service.client.set_setting("density", "compact")
    status, data, _ = service.client.request("GET", "/api/settings")
    assert status == 200 and data["settings"]["density"] == "compact"


def test_step_read_status(service):
    assert "queue" in service.client.state()


def test_step_fake_receiver_saw_the_media_reads(service):
    deadline = time.monotonic() + 120  # encoder start and HLS verification are real work; slow under fleet load (45 s was missed at load ~50)
    while time.monotonic() < deadline:
        if service.receiver.media_fetch_results or service.receiver.media_fetch_errors:
            break
        time.sleep(0.05)
    diagnosis = e2e.describe_failure(service.sandbox, service.proc, service.receiver)
    assert any(payload.get("type") == "LOAD" for _, payload in service.receiver.calls), (
        f"receiver never received a CASTV2 LOAD\n{diagnosis}"
    )
    assert not service.receiver.media_fetch_errors, diagnosis
    assert any(result.bytes_received > 0 for result in service.receiver.media_fetch_results), (
        f"receiver never read any media bytes\n{diagnosis}"
    )


def test_driver_is_correct_against_in_process_room(tmp_path):
    """Same driver, in-process portal host: proves the xfails blame the daemon."""
    from browser_journeys import Room
    media = [e2e.tiny_wav(tmp_path / f"c{i}.wav") for i in range(3)]
    room = Room([])
    # The journey host models no receiver identity, so give it the one the real
    # owner publishes (#5291): the same 64-hex id on the target route and in the gate.
    confirmed = "ab" * 32
    room.app._portal_upload_target = lambda: {"receiver": room.app.receiver, "target_id": confirmed,
                                              "active": False}
    served = room.server.dispatch

    def dispatch(action, payload):
        return room.app._portal_upload_target() if action == "upload_target" else served(action, payload)

    room.server.dispatch = dispatch
    probe = mock.Mock(has_video=False, audio_streams=[mock.Mock()], is_audio_only=True,
                      duration=0.2)
    try:
        client = e2e.PortalClient(room.port, pin="1234")
        client.login()
        with mock.patch("streamer.ffprobe", return_value=probe):
            for path in media:
                client.upload(path)
        ids = client.queue_ids()
        assert len(ids) == 3
        assert client.device_target() == confirmed
        status, refused, _ = client.request(
            "POST", "/api/action", {"action": "queue_play", "id": ids[0], "cast_target": "0" * 64})
        assert status == 409 and "Confirm Play to Device" in refused["error"], (
            "a play for a device the person never confirmed must stay refused (#5291)")
        assert client.state()["active"] is not True
        client.play_queue_item(ids[0])
        assert client.state()["active"] is True
        client.queue_edit("queue_move", id=ids[-1], position=0)
        assert client.queue_ids()[0] == ids[-1]
        client.queue_edit("queue_remove", id=ids[-1])
        assert len(client.queue_ids()) == 2
        client.set_setting("density", "compact")
        assert client.state()["queue_total"] == 2
    finally:
        room.close()


def test_stop_process_windows_terminates_only_owned_child_tree(monkeypatch, tmp_path):
    proc = mock.Mock(pid=12345)
    proc.poll.side_effect = [None, 1]
    proc.err_path = tmp_path / "stderr"
    proc.err_path.write_text("fixture diagnostics", encoding="utf-8")
    monkeypatch.setattr(e2e.sys, "platform", "win32")
    runner = mock.Mock()
    monkeypatch.setattr(e2e.subprocess, "run", runner)
    assert e2e.stop_process(proc, timeout=2) == "fixture diagnostics"
    args, kwargs = runner.call_args
    assert args[0][1:] == ["/PID", "12345", "/T", "/F"]
    assert kwargs["timeout"] == 2
    proc.kill.assert_not_called()
    proc.wait.assert_called_once_with(2)


def test_stop_process_windows_falls_back_when_tree_command_fails(monkeypatch):
    proc = mock.Mock(pid=12345)
    proc.poll.return_value = None
    proc.err_path = None
    monkeypatch.setattr(e2e.sys, "platform", "win32")
    monkeypatch.setattr(e2e.subprocess, "run", mock.Mock(side_effect=OSError("unavailable")))
    assert e2e.stop_process(proc, timeout=2) == ""
    proc.kill.assert_called_once_with()
    proc.wait.assert_called_once_with(2)


def test_stop_process_already_exited_windows_never_targets_pid(monkeypatch):
    proc = mock.Mock(pid=12345)
    proc.poll.return_value = 0
    proc.err_path = None
    monkeypatch.setattr(e2e.sys, "platform", "win32")
    runner = mock.Mock()
    monkeypatch.setattr(e2e.subprocess, "run", runner)
    assert e2e.stop_process(proc) == ""
    runner.assert_not_called()
    proc.kill.assert_not_called()
    proc.wait.assert_called_once_with(5)


def test_windows_sandbox_uses_native_profile_and_private_endpoint(monkeypatch, tmp_path):
    # No real daemon, receiver or subprocess is required to validate the env.
    box = object.__new__(e2e.Sandbox)
    box.root = tmp_path
    box.home = tmp_path / "home"
    box.block = tmp_path / "block"
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "outside"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "outside"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "outside"))
    monkeypatch.setenv("SystemRoot", "test-system-root")
    monkeypatch.setattr(e2e.sys, "platform", "win32")
    env = box.env()
    assert env["HOME"] == env["USERPROFILE"] == str(box.home)
    assert env["APPDATA"] == str(tmp_path / "config")
    assert env["LOCALAPPDATA"] == str(tmp_path / "data")
    assert env["TEMP"] == env["TMP"] == str(tmp_path / "tmp")
    assert any(k.upper() == "SYSTEMROOT" and v == "test-system-root"
               for k, v in env.items())
    import ipc_platform
    assert box.socket_path == ipc_platform.default_endpoint_path(env)
    assert box.socket_path.is_relative_to(tmp_path)
