"""POST /api/mix-projects: session, CSRF and host authority over HTTP (#6851)."""
import json

import pytest

import portal
import portal_commands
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


def test_mix_project_media_save_is_bound_to_the_current_queue_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix.json")
    rig = PortalRig()
    try:
        origin = f"http://{rig.host}"
        host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
        host = f"sc_portal_session={host_token}"

        def post(body):
            status, raw, _ = rig.request("POST", "/api/mix-projects", body,
                                         cookie=host, csrf=host_csrf, origin=origin)
            return status, json.loads(raw)

        status, body = post({"op": "create", "name": "Night"})
        assert status == 200
        pid = body["project"]["id"]
        rig.server.status_snapshot = lambda: {"queue": [{"id": "m1"}], "queue_revision": 7}
        status, body = post({"op": "save_media", "id": pid, "base_revision": 1,
                             "queue_revision": 6, "media": ["m1"]})
        assert (status, body["error"]) == (409, "queue_changed")
        status, body = post({"op": "save_media", "id": pid, "base_revision": 1,
                             "queue_revision": 7, "media": ["m1"]})
        assert (status, body["status"], body["revision"]) == (200, "saved", 2)
        rig.server.status_snapshot = lambda: {"queue": [{"id": "m2"}], "queue_revision": 8}
        status, body = post({"op": "save_media", "id": pid, "base_revision": 2,
                             "queue_revision": 8, "media": ["m1"]})
        assert (status, body["error"], body["missing"]) == (409, "media_changed", ["m1"])
    finally:
        rig.close()


@pytest.mark.parametrize("path,body,read", [
    ("/api/mix-projects", {"op": "list"}, True),
    ("/api/mix-projects", {"op": "get", "id": "none"}, True),
    ("/api/mix-projects", {"op": "create", "name": "Night"}, False),
    ("/api/mix-projects", {"op": ["list"]}, False),
    ("/api/mix-projects", b"not json", False),
    ("/api/update", {"action": "threads"}, True),
    ("/api/update", {"action": "failures", "since": 0}, True),
    ("/api/update", {"action": "console"}, True),
    ("/api/update", {"action": "store_notice"}, True),
    ("/api/update", {"action": "folders", "op": "state"}, True),
    ("/api/update", {"action": "playback", "op": "state"}, True),
    ("/api/update", {"action": "folders", "op": "library_remove"}, False),
    ("/api/update", {"action": "playback", "op": "bookmark_clear"}, False),
    ("/api/update", {"action": "check"}, False),
    ("/api/update", {"action": "signal"}, False),
    ("/api/update", {"action": ["threads"]}, False),
    ("/api/update", {}, False),
    ("/api/update", b"not json", False),
])
def test_only_listed_reads_leave_the_change_budget_alone(tmp_path, monkeypatch, path, body, read):
    """#9022: read bursts 16 and a change bursts 12, each in its own bucket (frozen clock)."""
    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix.json")
    rig = PortalRig()
    try:
        rig.server.request_limiter = portal_commands.ParticipantRateLimiter(clock=lambda: 0.0)
        token, csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
        participant = rig.server.session_participant(token)

        def post():
            return rig.request("POST", path, body, cookie=f"sc_portal_session={token}", csrf=csrf,
                               origin=f"http://{rig.host}")[0]

        burst = 16 if read else 12
        assert 429 not in [post() for _ in range(burst)]
        assert post() == 429
        untouched = rig.server.request_limiter.retry_after(participant, "mutation" if read else "read")
        assert untouched == 0
    finally:
        rig.close()


def test_pane_reads_never_share_the_status_poll_budget(tmp_path, monkeypatch):
    """Pane browsing drained the 4/s status bucket and got 429 (hosted run 51619641762)."""
    monkeypatch.setattr(portal_mix_projects, "store_path", lambda: tmp_path / "mix.json")
    rig = PortalRig()
    try:
        rig.server.request_limiter = portal_commands.ParticipantRateLimiter(clock=lambda: 0.0)
        token, csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
        participant = rig.server.session_participant(token)
        for _ in range(16):
            rig.request("POST", "/api/update", {"action": "threads"}, cookie=f"sc_portal_session={token}",
                        csrf=csrf, origin=f"http://{rig.host}")
        limiter = rig.server.request_limiter
        assert [limiter.retry_after(participant, "read") for _ in range(16)] == [0] * 16
    finally:
        rig.close()
