"""#9436: every route in the table meets each fault class and answers politely.

Fakes only (PortalRig on loopback). ``fault_sweep_baseline.json`` lists the known
gaps per problem with the issue that tracks them; a new gap and a fixed one both
fail, so it only ever shrinks. ``/api/action`` is swept as one route: each named
action, and the browser pass, are still owed under #9436.
"""
from __future__ import annotations

import errno
from http.client import HTTPConnection, HTTPException
import json
import re
import sqlite3
from pathlib import Path

import pytest

import errors
import portal_routing
from test_portal import PortalRig

BASELINE = Path(__file__).with_name("fault_sweep_baseline.json")
LEAKS = re.compile(r"Traceback|/usr/|/home/|/tmp/|\bNone\b|\bundefined\b|\bNaN\b|\b\w+(?:Error|Exception)\b")
FAILURES = (
    OSError(errno.ENOSPC, "No space left on device", "/home/x/queue.json"),
    sqlite3.OperationalError("database is locked"),
    ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"),
    FileNotFoundError(errno.ENOENT, "No such file or directory", "/usr/bin/ffmpeg"),
    RuntimeError("None"),
    TimeoutError("timed out"),
    ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
)


def _path(route) -> str:
    return route.path + "abcdef01" if route.prefix else route.path


def _problems(status: int, raw: bytes, *, must_refuse: bool) -> list[str]:
    if status < 400:
        return ["accepted"] if must_refuse else []
    try:
        reply = json.loads(raw)
        message = reply["error"]
    except (ValueError, KeyError, TypeError):
        return ["not-a-json-error"]
    found = []
    if not (isinstance(message, str) and message[:1].isupper() and message.rstrip()[-1:] in ".!?"
            and " " in message):
        found.append("not-a-sentence")
    if LEAKS.search(raw.decode("utf-8", "replace")):
        found.append("leak")
    if not reply.get("code"):
        found.append("no-code")
    elif reply["code"] not in errors.CATALOGUE:
        found.append("uncatalogued-code")
    return found


def _send(rig, method, path, body, cookie=None, csrf=None) -> tuple[int, bytes]:
    """Like ``PortalRig.request``, but never drains a success reply: event streams do not end."""
    headers = {"Host": rig.host, "Origin": f"http://{rig.host}", "Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["X-CSRF-Token"] = csrf
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    conn = HTTPConnection("127.0.0.1", rig.port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read() if response.status >= 400 else b""
    finally:
        conn.close()


def _cases(rig, route):
    """``(name, request kwargs, raw body, failing dependency)`` for one route."""
    token, csrf, _ = rig.server.create_session("Host", is_host=True)
    host = {"cookie": f"sc_portal_session={token}", "csrf": csrf}
    gone, gone_csrf, participant = rig.server.create_session("Guest", is_host=False)
    rig.server.revoke_participant(participant.id)
    writes = route.method in ("POST", "PUT")
    empty = {} if writes else None
    yield "anonymous", {}, empty, None
    yield "stale-token", {"cookie": "sc_portal_session=stale", "csrf": "stale"}, empty, None
    yield "revoked", {"cookie": f"sc_portal_session={gone}", "csrf": gone_csrf}, empty, None
    if writes:
        yield "malformed", host, b"{", None
        yield "not-an-object", host, b"[1]", None
        yield "wrong-types", host, {k: [None] for k in ("action", "op", "url", "name", "q", "id", "key",
                                                        "value", "text", "path", "settings")}, None
        yield "oversized", host, b'{"q":"' + b"a" * 100_000 + b'"}', None
    yield "missing-fields", host, empty, None
    for failure in FAILURES:
        yield f"dependency-{type(failure).__name__}", host, empty, failure


def _sweep(route) -> set[str]:
    gaps: set[str] = set()
    rig = PortalRig()
    try:
        working = rig.server.dispatch
        for name, auth, body, failure in list(_cases(rig, route)):
            reached = []

            def failing(action, payload, failure=failure, reached=reached):
                reached.append(action)
                raise failure

            rig.server.dispatch = failing if failure else working
            rig.server.request_limiter = type(rig.server.request_limiter)()  # judge the handler, not 429
            key = f"{route.method} {route.path} {name}"
            try:
                status, raw = _send(rig, route.method, _path(route), body, **auth)
            except TimeoutError:
                gaps.add(f"{key}: hung")
                continue
            except (OSError, HTTPException):
                gaps.add(f"{key}: dropped")
                continue
            refuse = bool(reached) or name in ("malformed", "not-an-object", "oversized")
            gaps.update(f"{key}: {problem}" for problem in _problems(status, raw, must_refuse=refuse))
        rig.server.dispatch = working
        assert rig.request("GET", "/api/config")[0] == 200, f"daemon unhealthy after {route.path}"
    finally:
        rig.close()
    return gaps


def _known(route) -> set[str]:
    where = f"{route.method} {route.path}"
    return {f"{where} {case}: {problem}"
            for problem, entry in json.loads(BASELINE.read_text("utf-8")).items()
            for case in entry["cases"].get(where, "").split()}


def test_the_baseline_names_only_enumerated_routes_and_an_issue():
    routes = {f"{route.method} {route.path}" for route in portal_routing.ROUTES}
    print(f"fault sweep: {len(portal_routing.ROUTES)} routes exercised")
    for entry in json.loads(BASELINE.read_text("utf-8")).values():
        assert entry["issue"] and set(entry["cases"]) <= routes


@pytest.mark.parametrize("route", portal_routing.ROUTES, ids=lambda r: f"{r.method} {r.path}")
def test_route_answers_each_fault_politely_and_stays_up(route):
    gaps, known = _sweep(route), _known(route)
    assert not gaps - known, "new gaps:\n" + "\n".join(sorted(gaps - known))
    assert not known - gaps, "fixed gaps, remove from the baseline:\n" + "\n".join(sorted(known - gaps))
