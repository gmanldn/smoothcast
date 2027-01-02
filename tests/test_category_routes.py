"""Category test: every portal route obeys the table-wide policy (#7104).

Members come from ``portal_routing.ROUTES``; a new route is covered automatically.
Exceptions live in ALLOW_* with a reason, so loosening policy is a visible diff.
"""
import collections

from portal_routing import ROUTES

MUTATING = {"POST", "PUT", "DELETE", "PATCH"}
KNOWN_METHODS = {"GET"} | MUTATING

# Public (no session) routes. Each needs a reason; add here only deliberately.
ALLOW_PUBLIC = {
    "/": "app shell", "/index.html": "app shell", "/nodes": "node list page",
    "/screen": "cast screen page", "/companion": "companion download page",
    "/donate": "blank holding page with no data, form or link out",
    "/companion/smoothcast-companion.zip": "companion download",
    "/api/config": "pre-login client config", "/api/openapi.json": "published contract",
    "/share/": "unguessable, revocable Smart Share bearer links on the home LAN",
    "/silence.wav": "static keep-alive audio", "/api/login": "obtains the session",
    "/api/launch-tab/release": "tab handoff before a session exists",
    "/mesh/library/": "peer replication, rate-limited per peer (#410)",
    "/mesh/file/": "peer bytes by content key",
    "/mesh/subtitles/": "answers the addresses of the mesh's own computers only (#10756)",
}
# Mutating routes allowed without CSRF (they establish or precede the session).
ALLOW_NO_CSRF = {"/api/login", "/api/launch-tab/release"}
# Mutating routes with no declared body schema; ratchet, may only shrink.
NO_SCHEMA_BASELINE = 0
DEBT_SCHEMA_BASELINE = 2


def _id(r):
    return f"{r.method} {r.path}"


def test_no_duplicate_method_path():
    count = collections.Counter((r.method, r.path) for r in ROUTES)
    assert [k for k, n in count.items() if n > 1] == []


def test_shape_is_sane():
    for r in ROUTES:
        assert r.method in KNOWN_METHODS, _id(r)
        assert r.path.startswith("/"), _id(r)
        assert r.handler, _id(r)
        if r.prefix:
            assert r.path.endswith("/"), f"prefix must end with / : {_id(r)}"


def test_only_allowlisted_routes_are_public():
    public = {r.path for r in ROUTES if not r.auth}
    assert public - set(ALLOW_PUBLIC) == set(), "new public route needs an ALLOW_PUBLIC reason"
    assert set(ALLOW_PUBLIC) - public == set(), "stale ALLOW_PUBLIC entry"


def test_every_mutating_route_requires_csrf_unless_allowlisted():
    bare = {r.path for r in ROUTES if r.method in MUTATING and not r.csrf}
    assert bare == ALLOW_NO_CSRF


def test_reads_never_demand_csrf():
    assert [_id(r) for r in ROUTES if r.method == "GET" and r.csrf] == []


def test_mutating_routes_declare_a_body_schema_with_ratcheted_debt():
    mutating = [r for r in ROUTES if r.method in MUTATING]
    assert sum(r.body_schema is None for r in mutating) <= NO_SCHEMA_BASELINE
    assert sum(r.body_schema == "debt" for r in mutating) <= DEBT_SCHEMA_BASELINE


def test_ratchets_are_not_stale():
    mutating = [r for r in ROUTES if r.method in MUTATING]
    assert sum(r.body_schema == "debt" for r in mutating) == DEBT_SCHEMA_BASELINE, "lower the baseline"
