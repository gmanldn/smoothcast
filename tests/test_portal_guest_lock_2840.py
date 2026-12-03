"""Locked-room enforcement at portal guest join (#2840, follow-up to #2818)."""
import json

import pytest

import participant_panel
import portal


@pytest.fixture
def server(tmp_path):
    srv = portal._PortalHTTPServer(("127.0.0.1", 0), "234567", lambda *_a: {})
    srv.guest_policy_path = tmp_path / "room_policy.json"
    yield srv
    srv.server_close()


def _write(server, text):
    server.guest_policy_path.write_text(text)


def _refused(server, **kw):
    with pytest.raises(portal.PortalRequestError) as err:
        server.create_session("Guest", **kw)
    assert err.value.status == 403 and err.value.code == "room.locked"
    assert err.value.message == participant_panel.GuestRefused.message
    return err.value


def test_unlocked_and_missing_policy_file_admit(server):
    server.create_session("A")                       # no file: documented defaults
    _write(server, json.dumps({"default_role": "viewer", "locked": False}))
    server.create_session("B")
    assert len(server.room.snapshot()["participants"]) == 2


@pytest.mark.parametrize("text", [
    json.dumps({"default_role": "viewer", "locked": True}),
    "{not json", "[]", "null", json.dumps({"default_role": "viewer"}),
    "\xff", "x" * 5000,
])
def test_locked_or_corrupt_policy_refuses_and_registers_nothing(server, text):
    _write(server, text)
    _refused(server)
    assert server.room.snapshot()["participants"] == []
    assert not server._sessions


def test_unreadable_policy_path_fails_closed(server):
    server.guest_policy_path.mkdir()                 # a directory: OSError on read
    _refused(server)
    assert not server._sessions


def test_lock_does_not_evict_or_affect_existing_guests_and_host(server):
    token, _csrf, guest = server.create_session("Sam")
    _write(server, json.dumps({"default_role": "viewer", "locked": True}))
    _refused(server)
    assert server.resume_session(token) is not None
    assert server.session_participant(token) == guest.id
    _t, _c, host = server.create_session("Host", is_host=True)
    assert host.id != guest.id
    assert len(server.room.snapshot()["participants"]) == 2


def test_refused_guest_does_not_evict_sessions_at_capacity(server, monkeypatch):
    monkeypatch.setattr(portal, "MAX_SESSIONS", 1)
    token, *_ = server.create_session("Sam")
    _write(server, json.dumps({"locked": True}))
    _refused(server)
    assert server.session_participant(token) is not None


def test_host_login_over_http_path_ignores_lock(server):
    _write(server, json.dumps({"locked": True}))
    token, _csrf, _p = server.login("127.0.0.1", "234567")  # bound to 127.0.0.1: host
    assert server.session_is_host(token)
    with pytest.raises(portal.PortalRequestError) as err:
        server.login("192.0.2.9", "234567")
    assert err.value.code == "room.locked"
