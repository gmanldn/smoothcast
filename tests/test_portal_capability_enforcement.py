"""Behavioural enforcement of the central route policy (#702).

``api_spec.ROUTE_CAPABILITIES`` declares each route's capability; these tests
prove the dispatcher actually enforces it: a guest session (not the host) is
refused every ``room:host`` route with ``portal.missing_capability`` before any
handler or dispatch runs, and the mesh routes honour ``mesh:read``.
"""
from __future__ import annotations

import json

import pytest

import api_spec
from test_portal import PortalRig

HOST_ROUTES = sorted((path, method) for (path, method), cap in api_spec.ROUTE_CAPABILITIES.items()
                     if cap == "room:host")
MESH_READS = sorted(path for (path, method), cap in api_spec.ROUTE_CAPABILITIES.items()
                    if cap == "mesh:read" and path.startswith("/api/mesh"))


@pytest.fixture()
def rig():
    r = PortalRig()
    yield r
    r.close()


def _cookie_name(rig):
    return "sc_portal_session"


def test_there_are_host_routes_to_check():
    assert len(HOST_ROUTES) >= 6 and MESH_READS


@pytest.mark.parametrize("path,method", HOST_ROUTES)
def test_guest_session_is_refused_every_host_route(rig, path, method):
    token, csrf, _ = rig.server.create_session("Guest", is_host=False)
    rig.calls.clear()
    status, body, _ = rig.request(method.upper(), path, {} if method == "post" else None,
                                  cookie=f"{_cookie_name(rig)}={token}",
                                  csrf=csrf if method != "get" else None,
                                  origin=f"http://{rig.host}")
    assert status == 403, (path, method, status, body[:120])
    assert json.loads(body).get("code") == "portal.missing_capability"
    assert rig.calls == [], "a refused guest must never reach the dispatcher"


@pytest.mark.parametrize("path,method", HOST_ROUTES)
def test_host_session_passes_the_capability_gate(rig, path, method):
    token, csrf, _ = rig.server.create_session("Host", is_host=True)
    rig.server._sessions[rig.server._session_key(token)].is_host = True  # as the login path does
    status, body, _ = rig.request(method.upper(), path, {} if method == "post" else None,
                                  cookie=f"{_cookie_name(rig)}={token}",
                                  csrf=csrf if method != "get" else None,
                                  origin=f"http://{rig.host}")
    code = json.loads(body).get("code") if body[:1] == b"{" else None
    assert code != "portal.missing_capability", (path, method, status)


@pytest.mark.parametrize("path", MESH_READS)
def test_mesh_routes_enforce_the_declared_mesh_read_capability(rig, path, monkeypatch):
    token, _csrf, _ = rig.server.create_session("Guest", is_host=False)
    cookie = f"{_cookie_name(rig)}={token}"
    monkeypatch.setattr(type(rig.server), "participant_capabilities",
                        lambda self, pid, *, host=False: {"room:read"})
    status, body, _ = rig.request("GET", path, cookie=cookie)
    assert status == 403
    assert json.loads(body).get("code") == "portal.missing_capability"


@pytest.mark.parametrize("path", MESH_READS)
def test_mesh_routes_still_refuse_anonymous_callers(rig, path):
    status, _body, _ = rig.request("GET", path)
    assert status == 401


SCREEN_UPDATE_ROUTES = [
    ("GET", "/api/screens", "room:read"),
    ("GET", "/api/screens/abcdef01/poll", "room:read"),
    ("POST", "/api/screens", "room:write"),
    ("POST", "/api/screens/abcdef01/command", "room:write"),
    ("POST", "/api/screens/abcdef01/report", "room:write"),
    ("DELETE", "/api/screens/abcdef01", "room:write"),
    ("GET", "/api/media/item1", "media:read"),
    ("GET", "/api/update", "room:read"),
    ("POST", "/api/update", "room:write"),
]


def test_screens_and_update_declare_the_capabilities_under_test():
    for method, path, cap in SCREEN_UPDATE_ROUTES:
        assert api_spec.required_capability(path, method) == cap, (method, path)


@pytest.mark.parametrize("method,path,cap", SCREEN_UPDATE_ROUTES)
def test_screens_and_update_enforce_their_declared_capability(rig, monkeypatch, method, path, cap):
    token, csrf, _ = rig.server.create_session("Guest", is_host=False)
    monkeypatch.setattr(type(rig.server), "participant_capabilities",
                        lambda self, pid, *, host=False: {"room:read", "room:write", "media:read"} - {cap})
    rig.calls.clear()
    status, body, _ = rig.request(method, path, {} if method == "POST" else None,
                                  cookie=f"{_cookie_name(rig)}={token}",
                                  csrf=csrf if method != "GET" else None,
                                  origin=f"http://{rig.host}")
    assert status == 403, (method, path, status, body[:120])
    assert json.loads(body).get("code") == "portal.missing_capability"
    assert rig.calls == []


@pytest.mark.parametrize("method,path,cap", SCREEN_UPDATE_ROUTES)
def test_screens_and_update_refuse_anonymous_callers(rig, method, path, cap):
    status, _body, _ = rig.request(method, path, {} if method == "POST" else None,
                                   origin=f"http://{rig.host}")
    assert status in (401, 403)


@pytest.mark.parametrize("method,path,cap", SCREEN_UPDATE_ROUTES)
def test_screens_and_update_admit_a_fully_capable_session(rig, method, path, cap):
    token, csrf, _ = rig.server.create_session("Host", is_host=True)
    status, body, _ = rig.request(method, path, {} if method == "POST" else None,
                                  cookie=f"{_cookie_name(rig)}={token}",
                                  csrf=csrf if method != "GET" else None,
                                  origin=f"http://{rig.host}")
    code = json.loads(body).get("code") if body[:1] == b"{" else None
    assert code != "portal.missing_capability", (method, path, status)


def test_stash_update_action_needs_the_update_capability_and_never_reaches_the_runner(rig, monkeypatch):
    """The stash action (#2889) rides POST /api/update, so it inherits room:write and host-only."""
    class Runner:
        calls = 0

        def stash_and_update(self, **_kw):
            Runner.calls += 1
            return {"ok": True}
    rig.server.update_runner = Runner()
    token, csrf, _ = rig.server.create_session("Guest", is_host=False)
    monkeypatch.setattr(type(rig.server), "participant_capabilities",
                        lambda self, pid, *, host=False: {"room:read", "media:read"})
    status, body, _ = rig.request("POST", "/api/update", {"action": "stash_update", "confirmed": True},
                                  cookie=f"{_cookie_name(rig)}={token}", csrf=csrf,
                                  origin=f"http://{rig.host}")
    assert status == 403 and json.loads(body).get("code") == "portal.missing_capability"
    assert Runner.calls == 0
