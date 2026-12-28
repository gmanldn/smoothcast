"""Default-run guards for the host Settings acceptance fixes (#3148).

The browser journeys (``test_major_browser_journeys_settings.py``) and the daemon
restart journey (``test_major_browser_journeys_settings_restart.py``) are opt-in; these run in
every suite.
"""
from __future__ import annotations

import json

import portal
from test_portal import PIN, PortalRig, login


def test_a_saved_room_name_is_the_room_name_from_the_first_request():
    server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, lambda *_: None, room_name="Den")
    try:
        assert server.room.name == "Den"
    finally:
        server.server_close()


def test_a_rename_is_live_even_when_the_host_only_saves_it():
    rig = PortalRig()
    saved = []

    def save_only(action, payload):  # the daemon's host: config only, no room update
        if action == "room_rename":
            saved.append(payload["name"])
            return {"name": payload["name"]}
        return "accepted"

    rig.server.dispatch = save_only
    try:
        status, data, cookie = login(rig, name="Host")
        assert status == 200
        status, body, _ = rig.request("POST", "/api/room/rename", {"name": "Den"}, cookie=cookie,
                                      csrf=data["csrf"], origin=f"http://{rig.host}")
        assert status == 200, body
        assert saved == ["Den"] and rig.server.room.name == "Den"
        assert json.loads(body)["room"]["name"] == "Den"
    finally:
        rig.close()


def test_update_requests_without_the_csrf_token_are_refused_before_they_spend_the_budget():
    rig = PortalRig()
    try:
        status, data, cookie = login(rig, name="Host")
        assert status == 200
        origin = f"http://{rig.host}"
        answers = [rig.request("POST", "/api/update", {"action": "threads"}, cookie=cookie,
                               csrf=bad, origin=origin)[0]
                   for bad in [None, "0" * len(data["csrf"])] * 15]  # beyond the 12-request burst
        assert set(answers) == {403}, answers
        status, body, _ = rig.request("POST", "/api/update", {"action": "threads"}, cookie=cookie,
                                      csrf=data["csrf"], origin=origin)
        assert status == 200, body
    finally:
        rig.close()
