"""Whole-table negative sweep of the central authorization policy (#702).

Every ``ROUTE_CAPABILITIES`` route that declares a capability must refuse (a) an
anonymous caller and (b) a paired session lacking exactly that capability,
before any handler or dispatch runs.
"""
from __future__ import annotations

import json
import re
import socket
import threading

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

def test_denied_action_discards_small_invalid_json_without_dispatch(rig, monkeypatch):
    import portal

    token, csrf, _ = rig.server.create_session("Guest", is_host=False)
    cap = api_spec.required_capability("/api/action", "POST")
    monkeypatch.setattr(type(rig.server), "participant_capabilities",
                        lambda self, pid, *, host=False: ALL_CAPS - {cap})
    original = portal._Handler._discard_denied_body
    drained = []

    def observe(handler):
        original(handler)
        drained.append(True)

    monkeypatch.setattr(portal._Handler, "_discard_denied_body", observe)
    status, body, _ = rig.request("POST", "/api/action", b"not-json",
                                  content_type="application/json",
                                  cookie=f"sc_portal_session={token}", csrf=csrf,
                                  origin=f"http://{rig.host}")
    assert status == 403 and json.loads(body)["code"] == "portal.missing_capability"
    assert drained == [True] and rig.calls == []


def test_denied_action_replies_when_small_body_follows_headers(rig, monkeypatch):
    """The capability denial drains a bounded in-flight body before replying (#4792)."""
    import portal

    token, csrf, _ = rig.server.create_session("Guest", is_host=False)
    cap = api_spec.required_capability("/api/action", "POST")
    monkeypatch.setattr(type(rig.server), "participant_capabilities",
                        lambda self, pid, *, host=False: ALL_CAPS - {cap})
    draining = threading.Event()
    original = portal._Handler._discard_denied_body

    def observe(handler):
        draining.set()
        original(handler)

    monkeypatch.setattr(portal._Handler, "_discard_denied_body", observe)
    request = (
        f"POST /api/action HTTP/1.1\r\nHost: {rig.host}\r\n"
        f"Origin: http://{rig.host}\r\n"
        f"Cookie: sc_portal_session={token}\r\n"
        f"X-CSRF-Token: {csrf}\r\nContent-Type: application/json\r\n"
        "Content-Length: 8\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    response = bytearray()
    with socket.create_connection(("127.0.0.1", rig.port), timeout=2) as client:
        client.settimeout(2)
        client.sendall(request)
        assert draining.wait(2), "server did not reach the denied-body drain"
        client.sendall(b"not-json")
        while chunk := client.recv(4096):
            response.extend(chunk)

    headers, body = response.split(b"\r\n\r\n", 1)
    assert headers.splitlines()[0].endswith(b"403 Forbidden")
    assert json.loads(body).get("code") == "portal.missing_capability"
    assert rig.calls == []


@pytest.mark.parametrize("headers", [
    [("Content-Length", "999999")], [("Content-Length", "-1")],
    [("Content-Length", "bad")], [("Content-Length", "2"), ("Content-Length", "2")],
    [("Content-Length", "2"), ("Transfer-Encoding", "chunked")],
])
def test_denied_body_never_reads_large_or_ambiguous_framing(headers):
    from email.message import Message
    from types import SimpleNamespace
    import portal

    message = Message()
    for key, value in headers:
        message[key] = value
    # No socket or stream: touching either would fail this test.
    portal._Handler._discard_denied_body(SimpleNamespace(headers=message))


def test_denied_body_drain_has_absolute_deadline(monkeypatch):
    from email.message import Message
    from types import SimpleNamespace
    import portal

    message = Message()
    message["Content-Length"] = "20"
    ticks = iter([10.0, 10.05, 10.30])
    monkeypatch.setattr(portal.time, "monotonic", lambda: next(ticks))
    waits, reads = [], []
    connection = SimpleNamespace(gettimeout=lambda: 5.0, settimeout=waits.append)

    def read1(n):
        reads.append(n)
        return b"x"

    handler = SimpleNamespace(headers=message, connection=connection,
                              rfile=SimpleNamespace(read1=read1))
    portal._Handler._discard_denied_body(handler)
    assert reads == [20]
    assert waits == [pytest.approx(0.20), 5.0]
