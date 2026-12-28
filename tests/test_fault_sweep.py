"""#9436: every route in the table meets each fault class and answers politely.

Fakes only (PortalRig on loopback). ``fault_sweep_baseline.json`` lists the known
gaps per problem with the issue that tracks them; a new gap and a fixed one both
fail, so it only ever shrinks. Each named ``/api/action`` action is swept too;
the browser pass is still owed under #9436. ``REACHED`` names the routes where the
injected dependency fault is proved to have happened; elsewhere the reply was judged
without one, so it is no proof of how a real failure is answered.
"""
from __future__ import annotations

import errno
from http.client import HTTPConnection, HTTPException
import json
import re
import sqlite3
from pathlib import Path

import pytest

import actions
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


# May only grow: a route that leaves this list no longer meets the fault it is swept with.
REACHED: frozenset[str] = frozenset({
    "GET /api/events",
    "GET /api/media/",
    "GET /api/settings",
    "GET /api/settings/shared",
    "GET /api/status",
    "POST /api/external/forget",
    "POST /api/receivers",
    "POST /api/sender/bind",
    "POST /api/sender/release",
    "POST /api/sender/report",
    "POST /api/uploads/target",
})
NOT_REACHED = "never-reached-the-dependency"
ACTION_ROUTE = portal_routing.match("POST", "/api/action")
# One well-formed request body per action, so a dependency fault gets past validation.
ACTION_BODIES = {
    **{name: {} for name in ("play_pause", "stop", "mute", "next", "previous", "subtitle_toggle")},
    "seek": {"value": 1}, "volume": {"value": 10}, "subtitle_delay": {"value": 1},
    "audio_delay": {"value": 1}, "audio_track": {"track_id": "off"},
    "subtitle_track": {"track_id": "off"}, "picture": {"reset": True}, "ab_repeat": {"op": "clear"},
    "recover": {"token": 1}, "music_autogain": {"value": True},
    "queue_play": {"id": "q1"}, "queue_vote": {"id": "q1", "value": True},
    **{name: {"id": "q1", "position": 0} for name in ("queue_remove", "queue_move", "queue_next")},
    "queue_clear": {},
    **{name: {"key": "qh:" + "0" * 32} for name in ("queue_add_key", "play_key")},
}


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


def _cases(rig, route, action=None):
    """``(name, request kwargs, raw body, failing dependency)`` for one route or action."""
    token, csrf, rig.sweep_host = rig.server.create_session("Host", is_host=True)
    host = {"cookie": f"sc_portal_session={token}", "csrf": csrf}
    gone, gone_csrf, participant = rig.server.create_session("Guest", is_host=False)
    rig.server.revoke_participant(participant.id)
    writes = route.method in ("POST", "PUT")
    empty = {} if writes else None
    wrong = {k: [None] for k in ("action", "op", "url", "name", "q", "id", "key",
                                 "value", "text", "path", "settings")}
    valid, missing, padded = empty, empty, b'{"q":"' + b"a" * 100_000 + b'"}'
    if action:
        rig.server.queue_ids = {"q1"}
        missing = {"action": action}
        valid = {**missing, **ACTION_BODIES[action]}
        if action.startswith("queue_") or action == "play_key":
            valid["queue_revision"] = 0
        wrong = {**{k: [None] for k in (*wrong, *ACTION_BODIES[action], "ids", "payload")}, **missing}
        padded = json.dumps({**valid, "pad": "a" * 100_000}).encode()
        empty = valid
    yield "anonymous", {}, empty, None
    yield "stale-token", {"cookie": "sc_portal_session=stale", "csrf": "stale"}, empty, None
    yield "revoked", {"cookie": f"sc_portal_session={gone}", "csrf": gone_csrf}, empty, None
    if writes:
        yield "malformed", host, b"{", None
        yield "not-an-object", host, b"[1]", None
        yield "wrong-types", host, wrong, None
        yield "oversized", host, padded, None
    yield "missing-fields", host, missing, None
    for failure in FAILURES:
        name = f"dependency-{type(failure).__name__}"
        # A fresh queue command ID each time, or the cached receipt answers instead.
        body = {**valid, "queue_command_id": name} if action and "queue_revision" in valid else valid
        yield name, host, body, failure


def _sweep(route, action=None, rig=None) -> set[str]:
    gaps: set[str] = set()
    own_rig = rig is None
    rig = rig or PortalRig()
    try:
        working, working_vote = rig.server.dispatch, rig.server.room.vote
        for name, auth, body, failure in list(_cases(rig, route, action)):
            reached = []

            def failing(action, payload, failure=failure, reached=reached):
                reached.append(action)
                raise failure

            rig.server.dispatch = failing if failure else working
            # Votes never reach the host: the room itself is their dependency.
            rig.server.room.vote = ((lambda *_, failing=failing: failing("queue_vote", {}))
                                    if failure and action == "queue_vote" else working_vote)
            rig.server.request_limiter = type(rig.server.request_limiter)()  # judge the handler, not 429
            key = f"{_where(route, action)} {name}"
            try:
                status, raw = _send(rig, route.method, _path(route), body, **auth)
            except TimeoutError:
                gaps.add(f"{key}: hung")
                continue
            except (OSError, HTTPException):
                gaps.add(f"{key}: dropped")
                continue
            if failure and not reached:
                gaps.add(f"{key}: {NOT_REACHED}")
            refuse = bool(reached) or name in ("malformed", "not-an-object", "oversized")
            gaps.update(f"{key}: {problem}" for problem in _problems(status, raw, must_refuse=refuse))
        rig.server.dispatch, rig.server.room.vote = working, working_vote
        assert rig.request("GET", "/api/config")[0] == 200, f"daemon unhealthy after {route.path}"
        rig.server.revoke_participant(rig.sweep_host.id)  # a shared daemon's room holds only so many
    finally:
        if own_rig:
            rig.close()
    return gaps


def _where(route, action=None) -> str:
    return f"{route.method} {route.path}" + (f" {action}" if action else "")


def _known(route, action=None) -> set[str]:
    where = _where(route, action)
    return {f"{where} {case}: {problem}"
            for problem, entry in json.loads(BASELINE.read_text("utf-8")).items()
            for case in entry["cases"].get(where, "").split()}


def test_the_baseline_names_only_enumerated_routes_and_an_issue():
    routes = {_where(route) for route in portal_routing.ROUTES}
    routes |= {_where(ACTION_ROUTE, action) for action in actions.WEB_ACTIONS}
    print(f"fault sweep: {len(portal_routing.ROUTES)} routes and "
          f"{len(actions.WEB_ACTIONS)} actions exercised")
    for entry in json.loads(BASELINE.read_text("utf-8")).values():
        assert set(entry["cases"]) <= routes
        assert entry["issue"] and entry["issue"] != 9436, "name the issue that fixes this kind, not the sweep"


@pytest.mark.parametrize("route", portal_routing.ROUTES, ids=lambda r: f"{r.method} {r.path}")
def test_route_answers_each_fault_politely_and_stays_up(route):
    gaps, known = {gap for gap in _sweep(route) if not gap.endswith(NOT_REACHED)}, _known(route)
    assert not gaps - known, "new gaps:\n" + "\n".join(sorted(gaps - known))
    assert not known - gaps, "fixed gaps, remove from the baseline:\n" + "\n".join(sorted(known - gaps))


def test_every_web_action_has_a_swept_request_body():
    assert set(ACTION_BODIES) == actions.WEB_ACTIONS


@pytest.mark.parametrize("action", sorted(actions.WEB_ACTIONS))
def test_action_answers_each_fault_politely_and_stays_up(action):
    gaps, known = _sweep(ACTION_ROUTE, action), _known(ACTION_ROUTE, action)
    assert not gaps - known, "new gaps:\n" + "\n".join(sorted(gaps - known))
    assert not known - gaps, "fixed gaps, remove from the baseline:\n" + "\n".join(sorted(known - gaps))


def test_one_daemon_survives_the_whole_sweep_without_a_restart():
    rig = PortalRig()
    try:
        serving = rig.thread
        dead = set()
        for route in portal_routing.ROUTES:
            dead |= _sweep(route, rig=rig)
        for action in sorted(actions.WEB_ACTIONS):
            dead |= _sweep(ACTION_ROUTE, action, rig=rig)
        assert serving.is_alive()
    finally:
        rig.close()
    assert not {gap for gap in dead if gap.endswith((": dropped", ": hung", ": leak"))}
    missed = {gap.rsplit(" ", 2)[0] for gap in dead if gap.endswith(NOT_REACHED)}
    reached = {_where(route) for route in portal_routing.ROUTES} - missed
    print(f"dependency fault proved on {len(reached)} of {len(portal_routing.ROUTES)} routes")
    assert reached >= REACHED, f"no longer meets its dependency fault: {sorted(REACHED - reached)}"
    assert reached <= REACHED, f"add to REACHED: {sorted(reached - REACHED)}"
