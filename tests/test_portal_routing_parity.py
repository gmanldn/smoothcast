"""The route table must agree with the published API contract (#689): no policy drift."""
import api_spec
import portal_routing as pr


def _declared(route):
    op = api_spec.PATHS.get(route.path, {}).get(route.method.lower())
    if op is None:
        return None
    sec = op.get("security") or [{}]
    names = {k for entry in sec for k in entry}
    return "session" in names, "csrf" in names


def test_auth_and_csrf_match_api_spec_where_declared():
    drift = {}
    for r in pr.ROUTES:
        if r.prefix:
            continue
        got = _declared(r)
        if got is not None and got != (r.auth, r.csrf):
            drift[f"{r.method} {r.path}"] = {"spec(auth,csrf)": got, "table": (r.auth, r.csrf)}
    assert not drift, drift


def _probe(path):
    """A concrete request path for a templated spec path."""
    return path.replace("{id}", "x")


def test_every_documented_operation_is_routed_with_matching_policy():
    """A documented endpoint must be in the route table with the declared auth/CSRF (#689)."""
    problems = {}
    for path, ops in api_spec.PATHS.items():
        for method, op in ops.items():
            route = pr.match(method.upper(), _probe(path))
            key = f"{method.upper()} {path}"
            if route is None:
                problems[key] = "no route"
                continue
            sec = op.get("security") or [{}]
            names = {k for entry in sec for k in entry}
            if (route.auth, route.csrf) != ("session" in names, "csrf" in names):
                problems[key] = f"table auth/csrf {(route.auth, route.csrf)} vs spec {sorted(names)}"
    assert not problems, problems


def test_mutating_routes_always_require_csrf_unless_public():
    for route in pr.ROUTES:
        if route.method in {"POST", "PUT", "DELETE", "PATCH"} and route.auth:
            assert route.csrf, f"{route.method} {route.path} is authenticated but not CSRF-protected"


# Mutating operations that document no request body. Bodiless by design are marked
# "none"; "debt" ones accept JSON or bytes today but the spec does not describe it yet.
NO_BODY_DECLARED = {
    "POST /api/update": "none",
    "POST /api/external/forget": "none",
    "POST /api/uploads/target": "none",
    "PUT /api/uploads/{id}": "none",            # raw chunk bytes, Content-Range header
    "DELETE /api/uploads/{id}": "none",
    "PUT /api/browser-source/{id}/{request}": "none",  # exact binary range, no JSON body
    "POST /api/uploads/{id}/complete": "none",
    "POST /api/share/pull/{id}/pause": "none",
    "DELETE /api/screens/{id}": "none",
    "POST /api/screens": "debt",
    "POST /api/screens/{id}/report": "debt",
    "POST /api/screens/{id}/command": "debt",
}


def test_mutating_operations_declare_a_body_or_are_listed_here():
    """A new POST/PUT/DELETE endpoint must declare a request body schema (#689)."""
    undeclared = {
        f"{method.upper()} {path}"
        for path, ops in api_spec.PATHS.items()
        for method, op in ops.items()
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"} and "requestBody" not in op
    }
    assert undeclared == set(NO_BODY_DECLARED), {
        "declare a requestBody for": sorted(undeclared - set(NO_BODY_DECLARED)),
        "now documented, drop from NO_BODY_DECLARED": sorted(set(NO_BODY_DECLARED) - undeclared)}


def test_every_mutating_route_declares_its_body_contract():
    """The route contract must name its schema or explicitly record body debt."""
    problems = {}
    for route in pr.ROUTES:
        if route.method not in {"POST", "PUT", "DELETE", "PATCH"}:
            continue
        if route.body_schema is None:
            problems[f"{route.method} {route.path}"] = "missing body schema"
            continue
        for path, ops in api_spec.PATHS.items():
            if pr.match(route.method, _probe(path)) is not route:
                continue
            op = ops.get(route.method.lower())
            if op is None:
                continue
            ref = (op.get("requestBody", {}).get("content", {})
                   .get("application/json", {}).get("schema", {}).get("$ref"))
            expected = ref.rsplit("/", 1)[-1] if ref else "none"
            # The screen API still accepts legacy JSON whose exact schema is not
            # documented. Keep that debt visible until the contract is written.
            if route.body_schema != expected and not (
                    route.body_schema == "debt" and path.startswith("/api/screens")):
                problems[f"{route.method} {path}"] = (
                    f"route={route.body_schema!r}, OpenAPI={expected!r}")
    assert not problems, problems
