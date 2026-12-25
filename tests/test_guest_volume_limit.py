"""Guests may set the TV or speaker to at most 60%; the host is unrestricted (#9668)."""
from types import SimpleNamespace

import pytest

from cast_receiver_audio import CastReceiverAudioMixin
import dlna
from dlna_receiver_port import DlnaReceiverPort
from headless_portal_transport import HeadlessTransportMixin
from portal_errors import PortalRequestError
import portal_screens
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
    port = SimpleNamespace(fresh_volume=lambda: volume)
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


def unreachable(*_args, **_kwargs):
    raise OSError("unreachable")


def test_failed_receiver_read_is_unknown_not_the_cache(monkeypatch):
    monkeypatch.setattr(dlna, "info", unreachable)
    renderer = DlnaReceiverPort(SimpleNamespace(supports_rendering_control=True, name="x", host="h", key="k"), cfg={})

    class Cast(CastReceiverAudioMixin):
        _device, _routing_bound = "tv", False
        _loaded = SimpleNamespace(wait=lambda _timeout: True)

        def _settle_timeout(self):
            return 0

        def _own_backend(self, _name):
            return unreachable

    for port in (renderer, Cast()):
        port._audio = {"volume": 90, "muted": False}  # turned down on the remote since
        assert port.fresh_volume() is None


def screen():
    registry = portal_screens.ScreenRegistry()
    added = registry.register("key", "p1", "Screen", {})

    def volume(value, **kwargs):
        registry.command(added.id, "volume", value=value, **kwargs)
        return added.orders[-1]["value"]

    def report(level, **extra):
        registry.report(added.id, "key", {"state": "idle", "volume": level, "play_seq": 0, **extra})

    return volume, report


def test_guest_cannot_undo_a_screen_order_not_yet_reported():
    volume, report = screen()
    report(90)
    volume(30)  # host
    report(90)  # heartbeat from before the screen applied it
    assert volume(89, guest=True) == 60


def test_screen_report_after_the_order_is_believed():
    volume, report = screen()
    volume(30)
    report(90, ack=1)  # applied, then turned up on the screen itself
    assert volume(70, guest=True) == 70


def test_unreported_screen_is_capped_and_a_retry_keeps_its_receipt():
    volume, report = screen()
    assert volume(99, guest=True) == 60
    report(80, ack=1)
    volume(70, guest=True, command_id="a")
    assert volume(70, guest=True, command_id="a") == 70
