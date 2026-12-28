"""#9744 a view-only guest may read the live transcript, never start or control it."""
from types import SimpleNamespace

import pytest

import api_spec
import portal_transcript
import room_policy

GUEST = room_policy.capabilities_for("view_only")


def _respond(op):
    dispatched, errors, sent = [], [], []
    server = SimpleNamespace(
        session_participant=lambda _token: "guest", _session_key=lambda _token: "key",
        session_key_has_capability=lambda _key, capability: capability in GUEST,
        dispatch=lambda name, payload: dispatched.append((name, payload)) or {"line": "text"})
    handler = SimpleNamespace(
        server=server, _cookie_token=lambda: "token",
        _error=lambda status, _message: errors.append(status),
        _send=lambda status, body: sent.append((status, body)))
    portal_transcript.respond(handler, {"op": op})
    return dispatched, errors, sent


def test_route_gate_lets_a_view_only_guest_through():
    assert api_spec.required_capability("/api/transcript", "post") in GUEST


def test_view_only_guest_reads_the_text_without_control():
    dispatched, errors, sent = _respond("status")
    assert errors == [] and sent == [(200, {"ok": True, "line": "text"})]
    assert dispatched[0][1]["op"] == "status" and dispatched[0][1]["_portal_host"] is False


@pytest.mark.parametrize("op", ["start", "stop", "install", "tv_on", "tv_off"])
def test_view_only_guest_cannot_start_or_control(op):
    dispatched, errors, sent = _respond(op)
    assert (dispatched, errors, sent) == ([], [403], [])
