"""A huge or infinite JSON number as a seek position or duration hint is refused, not raised."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

import cast_first_paint
import cast_receiver_port
import headless_owner
import headless_portal_transport
from portal_errors import PortalRequestError

HOSTILE = [10 ** 400, -(10 ** 400), float("inf"), float("nan")]


@pytest.mark.parametrize("value", HOSTILE, ids=["huge", "-huge", "inf", "nan"])
def test_portal_seek_refuses_hostile_position(value):
    owner = SimpleNamespace(
        room=SimpleNamespace(snapshot=lambda: {"playback": {"status": "playing"}}),
        handle=lambda command, args, load_wait=None: {"accepted": True})
    portal = SimpleNamespace(owner=owner, now_playing=None, _publish_portal_status=lambda: None)
    try:
        headless_portal_transport.HeadlessTransportMixin._transport(portal, "seek", {"value": value})
    except PortalRequestError as exc:
        assert exc.status == 400
    except OverflowError:
        pytest.fail("portal seek raised OverflowError")


@pytest.mark.parametrize("value", HOSTILE, ids=["huge", "-huge", "inf", "nan"])
def test_owner_external_seek_refuses_hostile_position(value):
    seen = []
    port = SimpleNamespace(control_external=lambda *a: seen.append(a) or True)
    owner = SimpleNamespace(external=SimpleNamespace(snapshot=lambda: {"can_seek": True}), external_poke=None)
    try:
        reply = headless_owner.HeadlessOwner._external_command(owner, port, "seek", {"position": value})
    except OverflowError:
        pytest.fail("owner seek raised OverflowError")
    assert reply["accepted"] is False and not seen


@pytest.mark.parametrize("value", HOSTILE, ids=["huge", "-huge", "inf", "nan"])
def test_receiver_port_external_seek_refuses_hostile_position(value):
    port = object.__new__(cast_receiver_port.CastReceiverPort)
    port._device = object()
    port._loaded = threading.Event()
    port._reservation = None  # object.__new__ skips __init__ (#8269 added the attribute)
    try:
        assert port.control_external("seek", value) is False
    except OverflowError:
        pytest.fail("control_external raised OverflowError")


@pytest.mark.parametrize("value", HOSTILE, ids=["huge", "-huge", "inf", "nan"])
def test_provisional_duration_hint_is_dropped(value):
    host = SimpleNamespace()
    server = SimpleNamespace()
    try:
        cast_first_paint.note(host, "/x.mkv", value)
        cast_first_paint.remember_upload(server, "u1", value)
    except OverflowError:
        pytest.fail("provisional duration raised OverflowError")
    assert not getattr(host, "_portal_provisional_durations", None)
    assert not getattr(server, "provisional_durations", None)
