"""POST /api/mix-projects: session, CSRF and host authority over HTTP (#6851)."""
import json

import portal_mix_projects
from test_portal import PIN, PortalRig


def test_mix_project_route_enforces_session_csrf_and_host_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix.json")
    rig = PortalRig()
    try:
        origin = f"http://{rig.host}"
        host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
        guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
        host = f"sc_portal_session={host_token}"
        guest = f"sc_portal_session={guest_token}"

        def post(body, cookie=None, csrf=None):
            status, raw, _ = rig.request("POST", "/api/mix-projects", body, cookie=cookie, csrf=csrf, origin=origin)
            return status, json.loads(raw)

        assert post({"op": "list"})[0] in (401, 403)  # no session or token
        assert post({"op": "list"}, host, "wrong")[0] == 403  # CSRF
        assert post({"op": "create", "name": "Night"}, guest, guest_csrf) == (403, {"ok": False, "error": "host_only"})
        status, body = post({"op": "create", "name": "Night", "media": ["m1"]}, host, host_csrf)
        assert status == 200 and body["project"]["name"] == "Night"
        pid = body["project"]["id"]
        status, body = post({"op": "list"}, guest, guest_csrf)  # guests may read
        assert status == 200 and body["current"] == pid
        status, body = post({"op": "save", "id": pid, "base_revision": 1, "media": ["m2"]}, host, host_csrf)
        assert (status, body["revision"]) == (200, 2)
        status, body = post({"op": "save", "id": pid, "base_revision": 1}, host, host_csrf)
        assert (status, body["status"]) == (409, "conflict")
        assert post({"op": "bogus"}, host, host_csrf)[0] == 400
    finally:
        rig.close()
