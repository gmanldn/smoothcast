"""#434: the OpenAPI description stays in step with the portal's routes."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import api_spec
from test_room_conformance import RoomHarness

ROOT = Path(__file__).resolve().parents[1]
# Route literals live wherever the portal split put them (#689).
SOURCES = ("portal.py", "portal_routing.py", "portal_sender_http.py", "portal_screens_http.py", "portal_mesh_http.py", "portal_library_http.py",
           "library_replication.py")


def source_routes() -> set[str]:
    found = set()
    for name in SOURCES:
        text = (ROOT / "src" / name).read_text(encoding="utf-8")
        for match in re.finditer(
            r'''["'`](\^?/(?:api|mesh|share)/[^"'`\s?\\)]*|/companion(?:/[\w.-]+)?|/screen|/nodes|/donate|/silence\.wav)''', text):
            found.add(re.split(r"\(", match.group(1).lstrip("^"))[0])
    return {route for route in found if "*" not in route}  # docstring wildcards are prose, not routes


def spec_regex(path: str) -> re.Pattern:
    return re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", re.escape(path).replace(r"\{", "{")
                                   .replace(r"\}", "}")) + "$")


def test_every_route_in_the_portal_source_is_documented():
    paths = list(api_spec.PATHS)
    undocumented = []
    for lit in sorted(source_routes()):
        ok = any(spec_regex(p).match(lit) or p.startswith(lit) for p in paths)
        if not ok:
            undocumented.append(lit)
    assert not undocumented, f"add these routes to src/api_spec.py: {undocumented}"


def test_every_documented_route_still_exists_in_the_source():
    literals = source_routes()
    missing = []
    for path in api_spec.PATHS:
        prefix = path.split("{")[0]
        if not any(lit.startswith(prefix) or prefix.startswith(lit) for lit in literals):
            missing.append(path)
    assert not missing, f"documented but not routed: {missing}"


def test_every_route_declares_a_capability():
    undeclared = [
        (path, method)
        for path, methods in api_spec.PATHS.items()
        for method in methods
        if (path, method) not in api_spec.ROUTE_CAPABILITIES
    ]
    assert not undeclared, (
        "declare a capability for these routes in src/api_spec.py: "
        + ", ".join(f"{method.upper()} {path}" for path, method in sorted(undeclared))
    )


def test_no_capability_for_an_undocumented_route():
    unknown = [
        (path, method)
        for (path, method) in api_spec.ROUTE_CAPABILITIES
        if path not in api_spec.PATHS or method not in api_spec.PATHS[path]
    ]
    assert not unknown, (
        "capability declared for a route that does not exist: "
        + ", ".join(f"{method.upper()} {path}" for path, method in sorted(unknown))
    )


def test_required_capability_lookups():
    assert api_spec.required_capability("/", "get") is None
    assert api_spec.required_capability("/api/login", "post") is None
    assert api_spec.required_capability("/api/status", "get") == "room:read"
    assert api_spec.required_capability("/api/action", "post") == "room:write"
    assert api_spec.required_capability("/api/uploads", "post") == "uploads:create"
    assert api_spec.required_capability("/api/mesh", "get") == "mesh:read"
    assert api_spec.required_capability("/api/media/{id}", "get") == "media:read"
    assert api_spec.required_capability("/api/missing", "get") is None


def test_public_routes_are_exactly_the_capability_none_routes():
    """Every route that needs no session declares no capability, and vice versa."""
    public = set()
    authed = set()
    for path, methods in api_spec.PATHS.items():
        for method, op in methods.items():
            is_public = op["security"] == [{}]
            (public if is_public else authed).add(path)
    capability_none = {
        path for (path, _method), cap in api_spec.ROUTE_CAPABILITIES.items() if cap is None
    }
    capability_required = {
        path
        for (path, _method), cap in api_spec.ROUTE_CAPABILITIES.items()
        if cap is not None
    }
    assert public == capability_none, (
        f"public routes differ from capability-None routes: "
        f"public-only={sorted(public - capability_none)}, "
        f"capability-only={sorted(capability_none - public)}"
    )
    assert authed == capability_required, (
        f"authenticated routes differ from capability-required routes: "
        f"authed-only={sorted(authed - capability_required)}, "
        f"capability-only={sorted(capability_required - authed)}"
    )


def test_spec_is_well_formed():
    spec = api_spec.spec()
    assert spec["openapi"].startswith("3.1") and spec["info"]["version"] == api_spec.API_VERSION
    schemas = spec["components"]["schemas"]
    for path, methods in spec["paths"].items():
        declared = set(re.findall(r"\{([^}]+)\}", path))
        for method, op in methods.items():
            assert method in {"get", "post", "put", "delete", "head"}
            assert op["summary"] and op["responses"] and "security" in op
            names = {p["name"] for p in op.get("parameters", []) if p["in"] == "path"}
            assert declared <= names, (path, method)
            ref = op.get("requestBody", {}).get("content", {}).get("application/json", {}) \
                .get("schema", {}).get("$ref")
            if ref:
                assert ref.rsplit("/", 1)[1] in schemas


def test_docs_file_matches_the_module():
    assert (ROOT / "docs/api/openapi.json").read_text(encoding="utf-8") == api_spec.dumps(), \
        "docs/api/openapi.json is stale (concurrent route merges: never hand-merge it, rebase then regenerate): PYTHONPATH=src python3 -c \"import api_spec;open('docs/api/openapi.json','w').write(api_spec.dumps())\""


def test_portal_serves_the_document_without_a_session():
    harness = RoomHarness(count=1)
    try:
        status, body, _ = harness.request("GET", "/api/openapi.json")
        assert status == 200 and body == json.loads(api_spec.dumps())
    finally:
        harness.close()


def test_unauthenticated_status_is_rejected():
    """GET /api/status requires a session (room:read capability)."""
    harness = RoomHarness(count=1)
    try:
        status, body, _ = harness.request("GET", "/api/status")
        assert status in (401, 403), f"expected 401/403, got {status}: {body}"
    finally:
        harness.close()


def test_authenticated_status_succeeds():
    """Authenticated GET /api/status returns 200 (all participants hold room:read)."""
    harness = RoomHarness(count=1)
    try:
        client = harness.login("alice")
        status, body, _ = client.status()
        assert status == 200
    finally:
        harness.close()


def test_unauthenticated_action_is_rejected():
    """POST /api/action requires a session (room:write capability)."""
    harness = RoomHarness(count=1)
    try:
        status, body, _ = harness.request("POST", "/api/action",
                                          {"action": "play_pause"})
        assert status in (401, 403), f"expected 401/403, got {status}: {body}"
    finally:
        harness.close()


def test_authenticated_action_succeeds():
    """Authenticated POST /api/action returns 202 (all participants hold room:write)."""
    harness = RoomHarness(count=1)
    try:
        client = harness.login("alice")
        status, body, _ = client.action({"action": "play_pause"})
        assert status == 202
    finally:
        harness.close()


def test_public_route_without_session_succeeds():
    """GET /api/config is public (no capability) and works without a session."""
    harness = RoomHarness(count=1)
    try:
        status, body, _ = harness.request("GET", "/api/config")
        assert status == 200
        assert "pin_required" in body
    finally:
        harness.close()


def test_unauthenticated_upload_is_rejected():
    """POST /api/uploads requires a session (uploads:create capability)."""
    harness = RoomHarness(count=1)
    try:
        status, body, _ = harness.request("POST", "/api/uploads",
                                          {"name": "film.mp4", "size": 100})
        assert status in (401, 403), f"expected 401/403, got {status}: {body}"
    finally:
        harness.close()


def test_concrete_request_paths_resolve_templated_capabilities():
    """Dispatch passes real paths; a templated route must not fall through to open (#702)."""
    assert api_spec.required_capability("/api/uploads/abc123/complete", "POST") == "uploads:manage"
    assert api_spec.required_capability("/api/uploads/abc123", "PUT") == "uploads:manage"
    assert api_spec.required_capability("/api/screens/s1/poll", "get") == "room:read"
    assert api_spec.required_capability("/api/media/x", "get") == "media:read"
    assert api_spec.required_capability("/api/uploads/target", "post") == "uploads:create"


def test_every_authenticated_dispatch_route_requires_a_capability():
    """The runtime route table and the capability table agree: no authed route is open."""
    import portal_routing
    sample = {("GET", "/api/libraries/"): "/api/libraries/o/f",
              ("GET", "/api/browser-source/"): "/api/browser-source/i/poll",
              ("PUT", "/api/browser-source/"): "/api/browser-source/i/r1",
              ("POST", "/api/uploads/"): "/api/uploads/id/complete",
              ("PUT", "/api/uploads/"): "/api/uploads/id",
              ("DELETE", "/api/uploads/"): "/api/uploads/id",
              ("GET", "/api/share/pull/"): "/api/share/pull/" + "1" * 24,
              ("POST", "/api/share/pull/"): "/api/share/pull/" + "1" * 24 + "/pause",
              ("GET", "/api/screens/"): "/api/screens/id",
              ("POST", "/api/screens/"): "/api/screens/id/command",
              ("DELETE", "/api/screens/"): "/api/screens/id",
              ("GET", "/api/media/"): "/api/media/id"}
    open_routes = []
    for route in portal_routing.ROUTES:
        if not route.auth:
            continue
        path = sample.get((route.method, route.path), route.path)
        if api_spec.required_capability(path, route.method) is None:
            open_routes.append((route.method, route.path))
    assert not open_routes, f"authenticated routes without a capability: {open_routes}"


@pytest.mark.parametrize("key", [None, True, False, 0, 1.5, [], {}, ["picture_hue"],
                                 {"key": "picture_hue"}, "", "unknown"])
@pytest.mark.parametrize("fenced", [False, True])
def test_picture_command_rejects_invalid_key_types_before_dispatch(key, fenced):
    import portal_commands as commands

    payload = {"key": key, "value": 0}
    fence = commands.CommandFence(session_id="0" * 32)
    with pytest.raises(commands.CommandError, match="Unknown picture setting") as error:
        if fenced:
            commands.parse_envelope({
                "client_id": "phone", "command_id": "picture",
                "expected_session_id": "0" * 32, "expected_revision": 0,
                "action": "picture", "payload": payload,
            })
        else:
            commands.legacy_envelope({"action": "picture", **payload}, fence,
                                     client_id="phone")
    assert error.value.status == 400
    assert fence.snapshot() == ("0" * 32, 0, "")


@pytest.mark.parametrize("payload,expected", [
    ({"key": "picture_hue", "value": -180}, {"key": "picture_hue", "value": -180.0}),
    ({"reset": True}, {"reset": True}),
])
def test_picture_command_preserves_valid_legacy_and_fenced_payloads(payload, expected):
    import portal_commands as commands

    fence = commands.CommandFence(session_id="0" * 32)
    legacy = commands.legacy_envelope({"action": "picture", **payload}, fence, client_id="phone")
    fenced = commands.parse_envelope({
        "client_id": "phone", "command_id": "picture",
        "expected_session_id": "0" * 32, "expected_revision": 0,
        "action": "picture", "payload": payload,
    })
    assert legacy.payload == fenced.payload == expected


@pytest.mark.parametrize("surface", ["folders", "playback"])
@pytest.mark.parametrize("op", [None, True, False, 0, 1.5, [], {}, ["state"], {"op": "state"}])
@pytest.mark.parametrize("host", [False, True])
def test_host_maintenance_rejects_non_text_operation_before_dispatch(surface, op, host):
    from types import SimpleNamespace
    import portal_host_maintenance as maintenance

    errors, sent, dispatches = [], [], []
    server = SimpleNamespace(session_key_is_host=lambda key: host,
                             _session_key=lambda token: "k",
                             dispatch=lambda *args: dispatches.append(args))
    handler = SimpleNamespace(server=server, _body_cache={"op": op},
                              _cookie_token=lambda: "t",
                              _error=lambda status, message: errors.append((status, message)),
                              _send=lambda status, body: sent.append((status, body)))
    getattr(maintenance, surface + "_response")(handler)
    assert len(errors) == 1 and errors[0][0] == (400 if host else 403)
    assert not sent and not dispatches


@pytest.mark.parametrize("surface", ["folders", "playback"])
def test_host_maintenance_valid_state_operation_still_dispatches(surface):
    from types import SimpleNamespace
    import portal_host_maintenance as maintenance

    sent, dispatches = [], []

    def dispatch(operation, payload):
        dispatches.append((operation, payload))
        return {"marker": "current"}

    handler = SimpleNamespace(
        server=SimpleNamespace(session_key_is_host=lambda key: True,
                               _session_key=lambda token: "k", dispatch=dispatch),
        _body_cache={"op": "state"}, _cookie_token=lambda: "t",
        _error=lambda *args: pytest.fail(str(args)),
        _send=lambda status, body: sent.append((status, body)))
    getattr(maintenance, surface + "_response")(handler)
    assert dispatches == [("host_" + surface, {"op": "state", "_portal_auth_key": "k"})]
    assert sent == [(200, {"ok": True, "marker": "current"})]
