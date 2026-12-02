"""Host-only room access from the browser: remove a guest, sign everyone out (#2156)."""
from __future__ import annotations

import json

import portal
from test_portal import PIN, PortalRig
import pytest


@pytest.fixture
def rig():
    value = PortalRig()
    try:
        yield value
    finally:
        value.close()


def _post(rig, body, token, csrf):
    status, raw, _ = rig.request("POST", "/api/room/access", body,
                                 cookie=f"sc_portal_session={token}", csrf=csrf,
                                 origin=f"http://{rig.host}")
    return status, json.loads(raw)


def test_guest_cannot_remove_anyone_or_sign_everyone_out(rig):
    host_token, _host_csrf, host = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _guest = rig.server.login("127.0.0.2", PIN, "Guest")
    old_pin = rig.server.pin
    status, _ = _post(rig, {"op": "remove", "participant_id": host.id}, guest_token, guest_csrf)
    assert status == 403
    status, _ = _post(rig, {"op": "sign_out_all", "confirmed": True}, guest_token, guest_csrf)
    assert status == 403
    assert rig.server.pin == old_pin and rig.server.session_is_host(host_token)


def test_host_removes_one_guest_and_keeps_the_room(rig):
    host_token, host_csrf, host = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, _guest_csrf, guest = rig.server.login("127.0.0.2", PIN, "Guest")
    status, body = _post(rig, {"op": "remove", "participant_id": guest.id}, host_token, host_csrf)
    assert status == 200 and body["removed"] is True
    assert rig.server.session_participant(guest_token) is None
    assert rig.server.session_participant(host_token) == host.id
    status, body = _post(rig, {"op": "remove", "participant_id": guest.id}, host_token, host_csrf)
    assert status == 200 and body["removed"] is False
    status, _ = _post(rig, {"op": "remove", "participant_id": host.id}, host_token, host_csrf)
    assert status == 400
    status, _ = _post(rig, {"op": "remove", "participant_id": 7}, host_token, host_csrf)
    assert status == 400


def test_sign_everyone_out_needs_confirmation_rotates_the_pin_and_hides_it(rig):
    host_token, host_csrf, _host = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, _guest_csrf, _guest = rig.server.login("127.0.0.2", PIN, "Guest")
    seen = []
    rig.server.pin_rotated = seen.append
    status, _ = _post(rig, {"op": "sign_out_all"}, host_token, host_csrf)
    assert status == 400 and rig.server.pin == PIN
    status, body = _post(rig, {"op": "sign_out_all", "confirmed": True}, host_token, host_csrf)
    assert status == 200 and body == {"ok": True, "signed_out": True}
    assert rig.server.pin != PIN and seen == [rig.server.pin]
    assert rig.server.session_participant(host_token) is None
    assert rig.server.session_participant(guest_token) is None


def test_unknown_action_is_refused_and_panel_is_served(rig):
    host_token, host_csrf, _host = rig.server.login("127.0.0.1", PIN, "Host")
    status, _ = _post(rig, {"op": "promote"}, host_token, host_csrf)
    assert status == 400
    assert 'id="roomAccessPanel"' in portal._HTML and "innerHTML" not in portal._HTML


def test_route_requires_a_session_and_csrf_token(rig):
    host_token, _host_csrf, _host = rig.server.login("127.0.0.1", PIN, "Host")
    _guest_token, _guest_csrf, guest = rig.server.login("127.0.0.2", PIN, "Guest")
    body = {"op": "remove", "participant_id": guest.id}
    origin = f"http://{rig.host}"
    status, _raw, _ = rig.request("POST", "/api/room/access", body, origin=origin)
    assert status in {401, 403}
    status, _raw, _ = rig.request("POST", "/api/room/access", body, origin=origin,
                                  cookie=f"sc_portal_session={host_token}", csrf="0" * 32)
    assert status == 403
    assert rig.server.room.snapshot()["participants"][-1]["id"] == guest.id
