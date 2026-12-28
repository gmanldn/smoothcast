"""Guest parity matrix (#9439): every registry action, four roles, over the real HTTP boundary.

The rows come from ``actions.REGISTRY``, so a new web action fails here until it has a
sample request. The same matrix is printed in the manual and compared below.
Receiver-side rules (the guest volume cap) are covered by test_guest_volume_limit.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import actions
import room_policy
from test_room_conformance import RoomHarness

MANUAL = Path(__file__).resolve().parents[1] / "docs" / "SmoothCast_Manual.md"
ROLES = ("host", "guest", "revoked", "unauthenticated")
_KEY = "qh:" + "0" * 32
# One valid request per web action; queue ids and revisions are filled in per run.
SAMPLES: dict[str, dict] = {
    "play_pause": {}, "stop": {}, "seek": {"value": 10}, "audio_track": {"track_id": "off"},
    "subtitle_track": {"track_id": "off"}, "picture": {"reset": True}, "volume": {"value": 30},
    "mute": {}, "next": {}, "previous": {}, "queue_play": {"id": "item-1"},
    "queue_remove": {"id": "item-1"}, "queue_move": {"id": "item-1", "position": 0},
    "queue_next": {"id": "item-1"}, "queue_clear": {}, "queue_vote": {"id": "item-1", "value": True},
    "queue_add_key": {"key": _KEY}, "play_key": {"key": _KEY}, "subtitle_delay": {"value": 1},
    "subtitle_toggle": {}, "audio_delay": {"value": 1}, "ab_repeat": {"op": "clear"},
    "recover": {"token": 1}, "music_autogain": {"value": True},
}
WEB = [(entry, web) for entry in actions.REGISTRY for web in entry.web]


def _allowed(entry: actions.Action, role: str) -> bool:
    return role == "host" or (role == "guest" and entry.permission == actions.PARTICIPANT)


def _client(room: RoomHarness, role: str):
    """A joined client of ``role``; only ``host`` is recognised as the host computer."""
    room.server.is_host_client = lambda _client: role == "host"
    client = room.login(role)
    assert room.server.session_is_host(client.cookie.split("=", 1)[1]) is (role == "host")
    client.status()  # a browser loads the queue (and its item ids) first
    if role == "revoked":
        assert room.server.revoke_participant(client.participant_id) == 1
    return client


def _send(room: RoomHarness, web: str, role: str) -> tuple[int, dict]:
    body = {"action": web, **SAMPLES[web]}
    if web.startswith("queue_") or web == "play_key":
        body.update(queue_revision=room.queue_revision, queue_command_id=f"{role}-{web}")
    if role == "unauthenticated":
        status, reply, _ = room.request("POST", "/api/action", body)
    else:
        status, reply, _ = _client(room, role).action(body)
    return status, reply


@pytest.fixture
def room():
    harness = RoomHarness(count=4)
    yield harness
    harness.close()


def test_every_web_action_has_a_sample_request():
    assert {web for _, web in WEB} == set(SAMPLES) == set(actions.WEB_ACTIONS)


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("entry,web", WEB, ids=[web for _, web in WEB])
def test_action_by_role(room, entry, web, role):
    if role == "guest":  # a guest acting while the host is in the room
        _client(room, "host")
    status, reply = _send(room, web, role)
    sent = [payload for name, payload in room.calls if name == web]
    if _allowed(entry, role):
        assert status == 202, reply
        if web != "queue_vote":  # votes are kept by the room, not sent to the host
            assert len(sent) == 1
        if web == "volume":  # only a guest's volume carries the cap marker
            assert bool(sent[0].get("guest")) is (role == "guest")
    else:
        assert status in (401, 403), reply
        assert str(reply.get("error", "")).strip()
        assert not sent


@pytest.mark.parametrize("web", [web for _, web in WEB])
def test_shared_action_needs_no_recognised_host(room, web):
    status, reply = _send(room, web, "guest")
    assert room.server.host_session_key() is None
    assert status == 202, reply


@pytest.mark.parametrize("web", [web for _, web in WEB])
def test_a_view_only_guest_can_change_nothing(room, tmp_path, web):
    """#9404: with the room set to view only, each control is refused and never reaches the host."""
    room.server.capability_policy_path = tmp_path / room_policy.FILE_NAME
    room_policy.save(room.server.capability_policy_path, "view_only")
    before = {item: set(voters) for item, voters in room.server.room.votes.items()}
    status, reply = _send(room, web, "guest")
    assert status == 403 and reply["code"] == "portal.missing_capability", reply
    assert web not in [name for name, _payload in room.calls]
    assert {item: set(voters) for item, voters in room.server.room.votes.items()} == before
    assert _send(room, web, "host")[0] == 202  # the preset binds guests, not the host


def render_matrix() -> str:
    """The manual's table, derived from the same rule the tests above enforce."""
    lines = ["| Action | Host | Guest | Removed guest | Not joined |", "|---|---|---|---|---|"]
    for entry in actions.REGISTRY:
        cells = ("Yes" if _allowed(entry, role) else "No" for role in ROLES)
        lines.append(f"| {entry.label} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def test_manual_prints_the_current_matrix():
    assert render_matrix() in MANUAL.read_text(encoding="utf-8"), (
        "update the guest parity table in the manual from render_matrix()")
