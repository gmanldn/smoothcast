"""Guests may set the TV or speaker to at most 60%; the host is unrestricted (#9668)."""
from types import SimpleNamespace

import pytest

from headless_portal_transport import HeadlessTransportMixin
from portal_errors import PortalRequestError
import volume_ceiling


@pytest.mark.parametrize("requested,current,expected", [
    (30, 90, 30), (60, None, 60), (100, 20, 60), (100, None, 60),
    (70, 80, 70),  # above the limit a guest may still lower
    (90, 80, None), (80, 80, None), (100, 61, None),
])
def test_guest_percent(requested, current, expected):
    assert volume_ceiling.guest_percent(requested, current) == expected


def host(volume, *, loading=False):
    sent = []
    port = SimpleNamespace(refresh_audio=lambda: {"volume": volume})
    owner = SimpleNamespace(
        bound_port=lambda: port, _load_idle=SimpleNamespace(is_set=lambda: not loading),
        room=SimpleNamespace(snapshot=lambda: {"playback": {"status": "playing"}}),
        handle=lambda command, args, **_: sent.append(args) or {"accepted": True})
    fake = type("Host", (HeadlessTransportMixin,), {})()
    fake.owner, fake._publish_portal_status = owner, lambda: None
    return fake, sent


def test_guest_is_capped_and_host_is_not():
    fake, sent = host(20)
    fake._transport("volume", {"value": 100, "guest": True})
    fake._transport("volume", {"value": 100})
    assert sent == [{"level": 0.6}, {"level": 1.0}]


def test_guest_cannot_raise_a_louder_tv():
    fake, sent = host(80)
    with pytest.raises(PortalRequestError, match="only turn it down"):
        fake._transport("volume", {"value": 90, "guest": True})
    assert sent == []


def test_guest_volume_held_during_a_load_never_passes_the_limit():
    fake, sent = host(80, loading=True)
    fake._transport("volume", {"value": 90, "guest": True})
    assert sent == [{"level": 0.6}]
