"""Headless host: a command's receipt survives a server restart over real HTTP (#5765)."""
import http.client
import json

import pytest

import headless_owner
import headless_portal as hp
import portal
import portal_command_ack
import portal_uploads
from command_journal import CommandJournal

PIN = "246810"
CALLS = []


@pytest.fixture(autouse=True)
def _stable_participant(monkeypatch, tmp_path):
    """Sessions are in memory, so a re-login after restart is a new participant. Pin one so the
    journal key matches across the restart and the replay path is what is under test."""
    original = portal._PortalHTTPServer.session_participant
    monkeypatch.setattr(portal._PortalHTTPServer, "session_participant",
                        lambda self, token: "p-fixed" if original(self, token) else None)
    real = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: real(
        tmp_path / "up", disk_usage=lambda p: None, active_playback_path=active_playback_path))
    CALLS.clear()


def _serve():
    class TV:
        name, host = "fake-tv", "127.0.0.1"
        load = pause = resume = stop = seek = set_volume = lambda self, *a: True

    owner = headless_owner.HeadlessOwner(port=TV())
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    original = host.dispatch

    def counting(scheduler):
        inner = original(scheduler)

        def run(action, payload):
            CALLS.append(action)
            return inner(action, payload)
        return run
    host.dispatch = counting
    return hp.HostedPortal(host, ("127.0.0.1", 0), PIN), owner


def _session(room):
    csrf = {}

    def call(method, path, body=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", room.port, timeout=10)
        head = {"Host": f"127.0.0.1:{room.port}", "Origin": f"http://127.0.0.1:{room.port}",
                "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {}), **csrf}
        conn.request(method, path, json.dumps(body) if body is not None else None, head)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")

    _, login, cookie = call("POST", "/api/login", {"pin": PIN, "name": "Host"})
    csrf["X-CSRF-Token"] = login["csrf"]
    cookie = cookie.split(";", 1)[0]
    return lambda method, path, body=None: call(method, path, body, cookie)


def _body(command_id, session_id, revision):
    return {"client_id": "phone", "command_id": command_id, "action": "play_pause",
            "expected_session_id": session_id, "expected_revision": revision, "payload": {}}


def test_receipt_replays_after_restart_without_reapplying():
    room, owner = _serve()
    try:
        owner.handle("play", {"media": "/m/a.wav"})
        room.publish()
        call = _session(room)
        state = call("GET", "/api/status")[1]["state"]
        body = _body("c-1", state["session_id"], state["revision"])
        status, first, _ = call("POST", "/api/action", body)
        assert status == 202 and CALLS.count("play_pause") == 1
    finally:
        room.close()
    applied = CALLS.count("play_pause")
    room2, _ = _serve()
    try:
        status, again, _ = _session(room2)("POST", "/api/action", body)  # the browser retries the same request
        assert status == 202
        assert (again["session_id"], again["revision"]) == (first["session_id"], first["revision"])
        assert CALLS.count("play_pause") == applied  # replayed from the journal, not re-run
    finally:
        room2.close()


def test_command_pending_at_restart_is_uncertain_not_rerun(tmp_path):
    import paths
    import portal_commands
    paths.state_dir().mkdir(parents=True, exist_ok=True)
    env = portal_commands.MutationEnvelope(
        client_id="phone", command_id="c-2", expected_session_id="a" * 32, expected_revision=0,
        action="play_pause", payload={})
    journal = CommandJournal(str(paths.state_dir() / "command-journal.sqlite3"))
    ack = portal_command_ack.PortalCommandAck(journal)
    assert ack.begin("p-fixed", "phone", "c-2", "play_pause", env.fingerprint())[0] == portal_command_ack.NEW
    journal.close()  # the process died with the command executing
    room, owner = _serve()
    try:
        owner.handle("play", {"media": "/m/a.wav"})
        room.publish()
        status, body, _ = _session(room)("POST", "/api/action", _body("c-2", "a" * 32, 0))
        assert status == 409 and body.get("code") == "command.not_confirmed"
        assert "play_pause" not in CALLS
    finally:
        room.close()
