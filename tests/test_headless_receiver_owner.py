"""The windowless core owns a receiver through ReceiverPort (#2007 step 3, #1232)."""
import threading

import pytest

import headless_cast_helper as helper
import headless_owner
import headless_portal as hp
from portal_errors import PortalRequestError


class Port:
    name = "127.0.0.1:1"
    host = "127.0.0.1"

    def __init__(self, ok=True):
        self.ok, self.loaded, self.gate = ok, [], threading.Event()

    def load(self, media):
        self.gate.wait(2)
        self.loaded.append(media)
        return self.ok

    pause = resume = stop = lambda self: True
    seek = set_volume = lambda self, value: True

    def view(self):
        return {"host": self.host, "state": "PLAYING", "has_info": True, "active": True}


def threaded_owner(port):
    done = threading.Event()
    spawned = []

    def spawn(work):
        def run():
            work()
            done.set()
        spawned.append(threading.Thread(target=run))
        spawned[-1].start()
    return headless_owner.HeadlessOwner(port=port, spawn=spawn), done


def test_async_play_is_accepted_at_once_and_a_failed_load_releases_ownership():
    port = Port(ok=False)
    owner, done = threaded_owner(port)
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"] is True
    assert owner.room.snapshot()["playback"]["status"] == "playing"  # before LOAD finishes
    port.gate.set()
    assert done.wait(3)
    assert owner.room.snapshot()["playback"]["owner"] is None
    assert owner.last_error


def test_receiver_view_reports_host_state_has_info_active():
    owner = headless_owner.HeadlessOwner(port=Port())
    assert owner.receiver_view() == {"host": "127.0.0.1", "state": "PLAYING", "has_info": True, "active": True}
    assert headless_owner.HeadlessOwner().receiver_view()["state"] == "OFFLINE"


def test_portal_play_goes_through_the_owner_and_status_reports_it(tmp_path):
    owner = headless_owner.HeadlessOwner(port=Port())
    owner._port.gate.set()
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    a, b = str(tmp_path / "a.wav"), str(tmp_path / "b.wav")
    host._enqueue([a, b])
    first = host._portal_queue_status()[0]["id"]
    host._portal_queue_action("queue_play", {"id": first})
    assert host.now_playing == a and host.status()["active"] is True
    host.on_next()
    assert host.now_playing == b
    with pytest.raises(PortalRequestError):
        host.on_next()
    assert host._portal_handle("upload_target", {})["active"] is True


def test_play_without_a_receiver_stays_a_409_with_the_honest_reason():
    host = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None)
    host._enqueue(["/m/a.wav"])
    with pytest.raises(PortalRequestError) as err:
        host._portal_queue_action("queue_play", {"id": host._portal_queue_status()[0]["id"]})
    assert err.value.status == 409 and "receiver" in str(err.value).lower()


def test_cast_helper_parses_catt_arguments_with_the_url_before_no_subs():
    args = ["-d", "Dev", "cast", "--stream-type", "live", "-l", "My Title", "http://h/x.m3u8", "--no-subs"]
    assert helper.parse(args) == ("http://h/x.m3u8", "My Title", "LIVE")
    with pytest.raises(ValueError):
        helper.parse(["-d", "Dev", "cast"])



class FakeBus:
    def __init__(self):
        self.published, self.closed = 0, False

    def publish(self, *a, **k):
        self.published += 1

    def emit_properties_changed(self, *a, **k):
        pass

    def close(self):
        self.closed = True


def test_mpris_commands_reach_the_receiver_through_the_owner_scheduler_and_stop_is_safe():
    import mpris_service
    port = Port()
    port.gate.set()
    owner = headless_owner.HeadlessOwner(port=port)
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    host._enqueue(["/m/a.wav"])
    host._cast_path("/m/a.wav", 0.0)
    served = hp.HostedPortal(host, ("127.0.0.1", 0), "246810")
    bus = FakeBus()
    try:
        service = hp.start_mpris(served, bus=bus)
        assert service is not None and bus.published == 1
        service._controller.pause()  # the same call a D-Bus Pause makes
        assert owner.room.snapshot()["playback"]["status"] == "paused"
        service._controller.play_pause()
        assert owner.room.snapshot()["playback"]["status"] == "playing"
        service._controller.stop()
        assert owner.room.snapshot()["playback"]["status"] == "idle"
    finally:
        mpris_service.stop()
        mpris_service.stop()
        served.close()
    assert bus.closed


def test_transport_without_a_receiver_is_an_honest_409():
    host = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda cfg: None)
    for operation in ("play_pause", "stop"):
        with pytest.raises(PortalRequestError) as err:
            host._portal_handle(operation, {})
        assert err.value.status == 409
    with pytest.raises(PortalRequestError) as err:
        host._portal_handle("seek", {"value": "x"})
    assert err.value.status == 400
