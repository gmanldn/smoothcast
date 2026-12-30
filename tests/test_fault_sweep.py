"""#9436: every route in the table meets each fault class and answers politely.

Fakes only (PortalRig on loopback). A route has two results. The first judges the requests
anyone can send. The second breaks the call the route depends on and passes only when that
call was made: ``fault_probes`` lists the routes where it is. Every other route's second
result is an expected failure reading "fault not reached", never a pass.

``fault_sweep_baseline.json`` lists the known gaps per problem with the issue that tracks
them; a new gap and a fixed one both fail. Each named ``/api/action`` action is swept too;
the browser pass is still owed under #9436.
"""
from __future__ import annotations

from contextlib import nullcontext
import errno
from http.client import HTTPConnection, HTTPException
import itertools
import json
import re
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

import actions
import errors
import fault_probes
import portal_routing
from mesh_share_app_transfer import ShareRefused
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


class FaultNotReached(AssertionError):
    """The route answered without calling the thing that was broken."""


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


def _broken_promise(probe, status: int, raw: bytes) -> list[str]:
    """What is wrong with the 200 from a route that carries on without the broken part."""
    text = raw.decode("utf-8", "replace")
    if status != 200:
        return ["did-not-carry-on"]
    found = ["leak"] if LEAKS.search(text) else []
    if probe.says_why:
        if re.search(r"^event: (final|done|off)", text, re.MULTILINE):
            found.append("claims-to-be-complete")
        last = re.search(r"(?:^|\n\n)event: error\ndata: (.*)\n\n\Z", text)
        found += _problems(500, last.group(1).encode(), must_refuse=True) if last else ["does-not-say-why"]
    return found + (["lost-its-content"] if probe.still not in text else [])


def _send(rig, method, path, body, cookie=None, csrf=None, whole=False) -> tuple[int, bytes]:
    """Like ``PortalRig.request``, but reads a success reply only if ``whole``: event streams do not end."""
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
        return response.status, response.read() if whole or response.status >= 400 else b""
    finally:
        conn.close()


def _cases(rig, route, action=None):
    """``(name, request kwargs, raw body, failing dependency, probe)`` for one route or action."""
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
    yield "anonymous", {}, empty, None, None
    yield "stale-token", {"cookie": "sc_portal_session=stale", "csrf": "stale"}, empty, None, None
    yield "revoked", {"cookie": f"sc_portal_session={gone}", "csrf": gone_csrf}, empty, None, None
    if writes:
        yield "malformed", host, b"{", None, None
        yield "not-an-object", host, b"[1]", None, None
        yield "wrong-types", host, wrong, None, None
        yield "oversized", host, padded, None, None
    yield "missing-fields", host, missing, None, None
    where = _where(route)
    probes = (fault_probes.PROBES.get(where, fault_probes.Probe()), *fault_probes.MORE.get(where, ()))
    if action:
        # Votes never reach the host: the room itself is their dependency.
        probes = (fault_probes.Probe("room.vote" if action == "queue_vote" else "dispatch"),)
    for probe, failure in itertools.product(probes, FAILURES):
        name = f"dependency-{type(failure).__name__}"
        # A fresh queue command ID each time, or the cached receipt answers instead.
        body = {**valid, "queue_command_id": name} if action and "queue_revision" in valid else valid
        yield name, host if probe.signed_in else {}, body or (probe.body if writes else None), failure, probe


def _sweep(route, action=None, rig=None, faults=None) -> set[str]:
    """Gaps found; ``faults`` True or False keeps only the broken-dependency or the other cases."""
    gaps: set[str] = set()
    own_rig = rig is None
    rig = rig or PortalRig()
    try:
        for name, auth, body, failure, probe in list(_cases(rig, route, action)):
            if faults is not None and faults != bool(failure):
                continue
            reached = []

            def failing(*_args, failure=failure, reached=reached, **_kwargs):
                reached.append(True)
                raise failure

            rig.server.request_limiter = type(rig.server.request_limiter)()  # judge the handler, not 429
            key = f"{_where(route, action)} {name}"
            carries_on = bool(probe and (probe.still or probe.says_why))
            with fault_probes.install(rig.server, probe, failing) if failure else nullcontext():
                try:
                    status, raw = _send(rig, route.method, probe and probe.path or _path(route), body,
                                        whole=carries_on, **auth)
                except TimeoutError:
                    gaps.add(f"{key}: hung")
                    continue
                except (OSError, HTTPException):
                    gaps.add(f"{key}: dropped")
                    continue
            if failure and not reached:
                gaps.add(f"{key}: {NOT_REACHED}")
            if carries_on:
                gaps.update(f"{key}: {problem}" for problem in _broken_promise(probe, status, raw))
                continue
            refuse = (bool(reached) or name in ("malformed", "not-an-object", "oversized")
                      or route.auth and name in ("anonymous", "stale-token", "revoked"))
            gaps.update(f"{key}: {problem}" for problem in _problems(status, raw, must_refuse=refuse))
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
    """The requests anyone can send. The broken dependency is judged on its own below."""
    gaps, known = _sweep(route, faults=False), {gap for gap in _known(route) if " dependency-" not in gap}
    assert not gaps - known, "new gaps:\n" + "\n".join(sorted(gaps - known))
    assert not known - gaps, "fixed gaps, remove from the baseline:\n" + "\n".join(sorted(known - gaps))


def _dependency_routes():
    for route in portal_routing.ROUTES:
        where = _where(route)
        why = ("it calls nothing that can fail" if where in fault_probes.NOTHING_TO_FAIL
               else "no request in fault_probes gets that far yet (#9436)")
        marks = () if where in fault_probes.PROBES else pytest.mark.xfail(
            strict=True, raises=FaultNotReached, reason=f"fault not reached: {why}")
        yield pytest.param(route, marks=marks, id=where)


@pytest.mark.parametrize("route", list(_dependency_routes()))
def test_route_meets_its_broken_dependency_and_answers_politely(route):
    gaps = _sweep(route, faults=True)
    missed = sorted(gap for gap in gaps if gap.endswith(NOT_REACHED))
    if missed:
        raise FaultNotReached("\n".join(missed))
    known = {gap for gap in _known(route) if " dependency-" in gap}
    assert not gaps - known, "new gaps:\n" + "\n".join(sorted(gaps - known))
    assert not known - gaps, "fixed gaps, remove from the baseline:\n" + "\n".join(sorted(known - gaps))


SAID = b'event: error\ndata: {"error":"The search stopped early.","code":"internal.unexpected"}\n\n'


@pytest.mark.parametrize("probe,status,raw,wrong", [
    (fault_probes.Probe(still="ready"), 200, b"ready", []),
    (fault_probes.Probe(still="ready"), 500, b"ready", ["did-not-carry-on"]),
    (fault_probes.Probe(still="ready"), 200, b"{}", ["lost-its-content"]),
    (fault_probes.Probe(still="ready"), 200, b"ready /home/x/queue.json", ["leak"]),
    (fault_probes.Probe(says_why=True), 200, b"event: source\ndata: {}\n\n" + SAID, []),
    (fault_probes.Probe(says_why=True), 200, b"event: source\ndata: {}\n\n", ["does-not-say-why"]),
    (fault_probes.Probe(says_why=True), 200, SAID + b"event: source\ndata: {}\n\n", ["does-not-say-why"]),
    (fault_probes.Probe(says_why=True), 200, b"event: done\ndata: {}\n\n" + SAID, ["claims-to-be-complete"]),
    (fault_probes.Probe(says_why=True), 200, SAID.replace(b"internal.unexpected", b"x"), ["uncatalogued-code"]),
])
def test_a_route_that_carries_on_is_still_judged(probe, status, raw, wrong):
    assert _broken_promise(probe, status, raw) == wrong


def test_the_probe_table_names_only_real_routes_once():
    routes = {_where(route) for route in portal_routing.ROUTES}
    assert set(fault_probes.PROBES) <= routes and set(fault_probes.MORE) <= set(fault_probes.PROBES)
    assert fault_probes.NOTHING_TO_FAIL <= routes - set(fault_probes.PROBES)


@pytest.mark.parametrize("failure,status,words", [
    (ShareRefused("The source computer is offline"), 503, "The source computer is offline."),
    (ConnectionError("share source did not answer"), 409,
     "The source computer did not answer. Check that it is on, then retry."),
    (ValueError("Invalid share link"), 409, "Invalid share link."),
])
def test_a_refused_share_pull_reads_as_a_sentence(failure, status, words):
    rig = PortalRig()
    try:
        token, csrf, _ = rig.server.create_session("Host", is_host=True)
        probe = fault_probes.PROBES["POST /api/share/pull"]
        with fault_probes.install(rig.server, probe, Mock(side_effect=failure)):
            got, raw = _send(rig, "POST", "/api/share/pull", probe.body, f"sc_portal_session={token}", csrf)
    finally:
        rig.close()
    assert (got, json.loads(raw)["error"]) == (status, words)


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
    assert not {gap for gap in dead if gap.endswith((": accepted", ": dropped", ": hung", ": leak"))}
    missed = {gap.rsplit(" ", 2)[0] for gap in dead if gap.endswith(NOT_REACHED)}
    reached = {_where(route) for route in portal_routing.ROUTES} - missed
    print(f"dependency fault proved on {len(reached)} of {len(portal_routing.ROUTES)} routes")
    expected = set(fault_probes.PROBES)
    assert reached >= expected, f"no longer meets its dependency fault: {sorted(expected - reached)}"
    assert reached <= expected, f"add to fault_probes: {sorted(reached - expected)}"
