"""Whole-table negative sweep of the central authorization policy (#702).

Every ``ROUTE_CAPABILITIES`` route that declares a capability must refuse (a) an
anonymous caller and (b) a paired session lacking exactly that capability,
before any handler or dispatch runs.
"""
from __future__ import annotations

import json
import re

import pytest

import api_spec
from test_portal import PortalRig

# Routes whose handler resolves identity/existence itself before the generic gate:
# /api/session answers from the cookie alone (every paired session holds room:read),
# and a browser-source poll 404s an unknown source token. Neither yields data to an
# anonymous caller; they are listed so a new exception must be added deliberately.
HANDLER_CHECKED = {("/api/session", "get"), ("/api/browser-source/{id}/poll", "get")}
GATED = sorted((path, method) for (path, method), cap in api_spec.ROUTE_CAPABILITIES.items()
               if cap is not None and (path, method) not in HANDLER_CHECKED)
ALL_CAPS = {cap for cap in api_spec.ROUTE_CAPABILITIES.values() if cap is not None}


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "abcdef01", path)


@pytest.fixture()
def rig():
    r = PortalRig()
    yield r
    r.close()


def test_every_route_in_the_table_has_a_known_method_and_capability_shape():
    assert GATED
    for (path, method), cap in api_spec.ROUTE_CAPABILITIES.items():
        assert method in {"get", "post", "put", "delete"}, (path, method)
        assert cap is None or re.fullmatch(r"[a-z]+:[a-z]+", cap), (path, cap)


@pytest.mark.parametrize("path,method", GATED)
def test_concrete_path_resolves_to_the_declared_capability(path, method):
    assert api_spec.required_capability(_concrete(path), method.upper()) \
        == api_spec.ROUTE_CAPABILITIES[(path, method)]


@pytest.mark.parametrize("path,method", GATED)
def test_anonymous_caller_is_refused_every_gated_route(rig, path, method):
    rig.calls.clear()
    status, _body, _ = rig.request(method.upper(), _concrete(path),
                                   {} if method in ("post", "put") else None,
                                   origin=f"http://{rig.host}",
                                   retry_transient=True)  # refused before dispatch: idempotent
    assert status in (401, 403), (path, method, status)
    assert rig.calls == []


@pytest.mark.parametrize("path,method", GATED)
def test_session_missing_exactly_the_declared_capability_is_refused(rig, monkeypatch, path, method):
    cap = api_spec.ROUTE_CAPABILITIES[(path, method)]
    token, csrf, _ = rig.server.create_session("Guest", is_host=False)
    monkeypatch.setattr(type(rig.server), "participant_capabilities",
                        lambda self, pid, *, host=False: ALL_CAPS - {cap})
    rig.calls.clear()
    status, body, _ = rig.request(method.upper(), _concrete(path),
                                  {} if method in ("post", "put") else None,
                                  cookie=f"sc_portal_session={token}",
                                  csrf=csrf if method != "get" else None,
                                  origin=f"http://{rig.host}",
                                  retry_transient=True)  # refused before dispatch: idempotent
    assert status == 403, (path, method, status, body[:120])
    assert json.loads(body).get("code") == "portal.missing_capability"
    assert rig.calls == []
