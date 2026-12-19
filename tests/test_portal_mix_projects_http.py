"""POST /api/mix-projects: session, CSRF and host authority over HTTP (#6851)."""
import json

import portal
import portal_mix_projects
from test_portal import PIN, PortalRig


def test_mix_project_route_enforces_session_csrf_and_host_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix.json")
    failures = []
    describe = portal.failure_boundary.describe
    monkeypatch.setattr(portal.failure_boundary, "describe",
                        lambda exc: (failures.append(f"{type(exc).__name__}: {exc}") or describe(exc)))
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
        status, body = post({"op": "create", "name": "Night", "media": ["m1", "missing"],
                             "mix": {"audio": "original"},
                             "subtitle": {"subs": "auto"}}, host, host_csrf)
        assert status == 200 and body["project"]["name"] == "Night"
        pid = body["project"]["id"]
        rig.server.status_snapshot = lambda: {"queue": [{"id": "m1"}, {"id": "m2"}, {"id": None}]}
        status, body = post({"op": "get", "id": pid}, guest, guest_csrf)
        assert status == 200 and body["media"] == {"present": ["m1"], "missing": ["missing"]}
        rig.server.status_snapshot = lambda: None
        status, body = post({"op": "get", "id": pid}, guest, guest_csrf)
        assert status == 200 and "media" not in body  # unknown availability is not reported as missing
        status, body = post({"op": "list"}, guest, guest_csrf)  # guests may read
        assert status == 200 and body["current"] == pid
        status, body = post({"op": "save", "id": pid, "base_revision": 1, "media": ["m2"],
                             "mix": {"audio": "original"},
                             "subtitle": {"subs": "auto"}}, host, host_csrf)
        assert (status, body["revision"]) == (200, 2)
        status, body = post({"op": "save", "id": pid, "base_revision": 1}, host, host_csrf)
        assert (status, body["status"]) == (409, "conflict")
        assert post({"op": "apply", "id": pid, "base_revision": 1}, guest, guest_csrf)[0] == 403
        status, body = post({"op": "apply", "id": pid, "base_revision": 2}, host, host_csrf)
        assert status == 200 and body.get("revision") == 2, (status, body, rig.calls, failures)
        assert body["settings"]["audio"] == "original"
        assert all(action != "command" for action, _payload in rig.calls)
        assert post({"op": "bogus"}, host, host_csrf)[0] == 400
    finally:
        rig.close()
