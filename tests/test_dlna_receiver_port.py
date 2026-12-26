"""DlnaReceiverPort against the in-process fake renderer: transport, view, errors, polling (#2007)."""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import dlna  # noqa: E402
import dlna_receiver_port  # noqa: E402
import receiver_ports  # noqa: E402
from fake_receivers import FakeDlnaRenderer, allow_loopback  # noqa: E402
from headless_owner import HeadlessOwner  # noqa: E402


def fake_media(path: Path):
    path.write_bytes(b"x" * 64)
    return mock.Mock(path=path, vcodec="h264", acodec="aac", pix_fmt="yuv420p",
                     width=1280, height=720, fps=25.0, duration=600.0)


@pytest.fixture
def tv():
    with allow_loopback(), FakeDlnaRenderer(name="Den TV") as fake:
        yield fake


@pytest.fixture
def clip(tmp_path):
    return tmp_path / "Film.mp4"


@pytest.fixture
def port(tv, clip):
    media = fake_media(clip)
    port = dlna_receiver_port.DlnaReceiverPort(
        tv.renderer(), probe=lambda _path: media, local_ip=lambda _host: "127.0.0.1")
    yield port
    port.close()


def test_load_starts_the_renderer_and_serves_the_real_url(tv, port, clip):
    assert port.load(str(clip)) is True
    assert tv.state == "PLAYING" and tv.uri.startswith("http://127.0.0.1:")
    assert port.has_session
    status, _headers, body = tv.fetch_media(tv.uri)
    assert status in (200, 206) and len(body) == 64


def test_transport_commands_reach_the_renderer(tv, port, clip):
    assert port.load(str(clip))
    assert port.pause() and tv.state == "PAUSED_PLAYBACK"
    assert port.resume() and tv.state == "PLAYING"
    assert port.seek(125.0) and tv.position == 125.0
    assert port.set_volume(0.4) and tv.volume == 40
    assert port.stop() and tv.state == "STOPPED"
    assert not port.has_session
    assert port.stop() is False  # nothing left to stop


def test_view_reports_host_state_has_info_active(tv, port, clip):
    assert port.view() == {"host": "127.0.0.1", "state": "IDLE", "has_info": True, "active": False}
    port.load(str(clip))
    assert port.view() == {"host": "127.0.0.1", "state": "PLAYING", "has_info": True, "active": True}
    tv.drop("GetTransportInfo", times=5)
    assert port.view() == {"host": "127.0.0.1", "state": "OFFLINE", "has_info": False, "active": False}


def test_renderer_refusing_a_command_is_refused_not_raised(tv, port, clip):
    port.load(str(clip))
    tv.fail("Pause", upnp_code=701)
    assert port.pause() is False
    tv.fail("Seek", upnp_code=710)
    assert port.seek(5) is False


def test_volume_is_refused_without_rendering_control(clip):
    with allow_loopback(), FakeDlnaRenderer(rendering_control=False) as bare:
        media = fake_media(clip)
        port = dlna_receiver_port.DlnaReceiverPort(
            bare.renderer(), probe=lambda _p: media, local_ip=lambda _h: "127.0.0.1")
        port.load(str(clip))
        assert port.set_volume(0.5) is False and bare.calls_of("SetVolume") == []
        port.close()


def test_failed_set_uri_is_a_refused_load_and_never_stops_a_foreign_film(tv, port, clip):
    tv.state, tv.uri = "PLAYING", "http://other/film"
    tv.fail("SetAVTransportURI", upnp_code=501)
    assert port.load(str(clip)) is False
    assert port.last_error == dlna_receiver_port.REFUSED
    assert tv.calls_of("Stop") == [] and not port.has_session


def test_unsupported_format_maps_to_the_desktop_message_and_code(tv, port, clip):
    with mock.patch.object(dlna, "negotiate_media_type", side_effect=dlna.DlnaError("none")), \
            mock.patch.object(dlna_receiver_port.error_log, "log") as log:
        assert port.load(str(clip)) is False
    assert port.last_error == dlna_receiver_port.NO_FORMAT
    assert log.call_args.kwargs["code"] == "cast.no_supported_format"


def test_probe_failure_is_a_refused_load(tv, clip):
    def boom(_path):
        raise OSError("unreadable")
    port = dlna_receiver_port.DlnaReceiverPort(tv.renderer(), probe=boom)
    assert port.load(str(clip)) is False
    assert tv.calls_of("SetAVTransportURI") == [] and tv.calls_of("Stop") == []


def test_second_load_replaces_the_session_without_stopping_the_renderer(tv, port, clip):
    port.load(str(clip))
    assert port.load(str(clip))
    assert tv.calls_of("Stop") == [] and tv.state == "PLAYING"


def test_transport_waits_for_a_pending_load(tv, port, clip):
    port.begin_load()
    done = []
    worker = threading.Thread(target=lambda: done.append(port.pause()))
    worker.start()
    worker.join(0.2)
    assert worker.is_alive()  # held behind the LOAD
    port.load(str(clip))
    worker.join(5)
    assert done == [True] and tv.state == "PAUSED_PLAYBACK"


def test_poller_feeds_position_and_state_into_the_room(tv, port, clip):
    owner = HeadlessOwner(port=port)
    assert owner.handle("play", {"media": str(clip)})["accepted"]
    seen = []
    poller = dlna_receiver_port.DlnaStatusPoller(
        port, lambda name, info: (seen.append((name, info)),
                                  owner.room.observe_receiver_status(name, info)),
        lambda: None, 1.0)
    tv.advance(42)
    assert poller.tick() is True
    assert seen[0][0] == port.name and seen[0][1]["current_time"] == 42.0
    playback = owner.room.snapshot()["playback"]
    assert playback["status"] == "playing" and playback["position"] == 42.0
    port.pause()
    poller.tick()
    assert owner.room.snapshot()["playback"]["status"] == "paused"


def test_poller_keeps_the_queue_item_so_next_and_previous_work(tv, port, clip):
    second = clip.with_name("Second.mp4")
    second.write_bytes(b"x" * 64)
    owner = HeadlessOwner(port=port)
    for media in (clip, second):
        assert owner.handle("queue.add", {"media": str(media)})["accepted"]
    assert owner.handle("play", {"media": str(clip)})["accepted"]
    poller = dlna_receiver_port.DlnaStatusPoller(
        port, owner.room.observe_receiver_status, lambda: None, 1.0)
    for delta, expected in ((1, second), (-1, clip)):
        tv.advance(5)
        assert poller.tick() is True
        assert owner.room.snapshot()["playback"]["item"] != tv.renderer().name
        assert owner.step(delta)["accepted"]
        assert owner.room.snapshot()["playback"]["item"] == str(expected)


def test_poller_skips_when_no_session(tv, port):
    seen = []
    assert dlna_receiver_port.DlnaStatusPoller(port, lambda *a: seen.append(a), lambda: None, 1).tick() is False
    assert seen == []


def test_end_of_media_is_observed_as_idle(tv, port, clip):
    owner = HeadlessOwner(port=port)
    owner.handle("play", {"media": str(clip)})
    tv.advance(10_000)  # past the fake's duration -> STOPPED
    owner.room.observe_receiver_status(port.name, port.poll())
    assert owner.room.snapshot()["playback"]["status"] == "idle"


# -- natural end of media (#9947) ------------------------------------------------------------

class Ends:
    """A poller over ``port`` recording what reaches the room and each end reported."""

    def __init__(self, port, clip):
        self.fired, self.seen = [], []
        port.on_media_end = self.fired.append
        assert port.load(str(clip))
        self.poller = dlna_receiver_port.DlnaStatusPoller(
            port, lambda _name, info: self.seen.append(info and info["player_state"]),
            lambda: None, 1.0)

    def tick(self, times=1):
        for _ in range(times):
            self.poller.tick()


def play_to(tv, ends, position):
    tv.position, tv.state = float(position), "PLAYING"
    ends.tick()


def test_natural_end_is_reported_once_and_never_reaches_the_room_as_idle(tv, port, clip):
    ends = Ends(port, clip)
    play_to(tv, ends, 3596)
    tv.advance(10)
    ends.tick()
    assert ends.fired == []  # one stopped reading is not enough
    ends.tick(3)
    assert ends.fired == [str(clip)] and ends.seen == ["PLAYING"]


def test_playback_restarted_at_the_tv_after_the_end_is_observed_as_usual(tv, port, clip):
    ends = Ends(port, clip)
    play_to(tv, ends, 3596)
    tv.state = "STOPPED"
    ends.tick(2)
    play_to(tv, ends, 100)  # its remote starts the film again
    tv.state = "STOPPED"
    ends.tick()
    assert ends.seen[-1] == "IDLE" and ends.fired == [str(clip)]


@pytest.mark.parametrize("case", ["early", "paused", "no_length", "no_position"])
def test_a_stop_that_is_not_a_natural_end_is_only_observed(tv, port, clip, case):
    ends = Ends(port, clip)
    if case == "no_length":
        tv.duration = 0.0
    play_to(tv, ends, {"early": 3590, "no_position": 0}.get(case, 3596))
    if case == "paused":
        tv.state = "PAUSED_PLAYBACK"
        ends.tick()
    tv.state = "STOPPED"
    ends.tick(3)
    assert ends.fired == [] and ends.seen[-1] == "IDLE"


@pytest.mark.parametrize("between", ["playing", "unreachable"])
def test_stopped_readings_must_be_consecutive(tv, port, clip, between):
    ends = Ends(port, clip)
    play_to(tv, ends, 3596)
    tv.state = "STOPPED"
    ends.tick()
    if between == "playing":
        play_to(tv, ends, 100)
    else:
        tv.drop("GetTransportInfo", times=2)  # the read and its one retry
        ends.tick()
    tv.state = "STOPPED"
    ends.tick()
    assert ends.fired == []


@pytest.mark.parametrize("action", ["stop", "seek", "pause", "reload", "failed_reload"])
def test_our_own_commands_are_never_a_natural_end(tv, port, clip, action):
    ends = Ends(port, clip)
    play_to(tv, ends, 3596)
    if action == "stop":
        assert port.stop()
    elif action == "seek":
        assert port.seek(10)
    elif action == "pause":
        assert port.pause()
    else:
        if action == "failed_reload":
            tv.fail("SetAVTransportURI", upnp_code=716)
        assert port.load(str(clip)) is (action == "reload")
    tv.state = "STOPPED"
    ends.tick(3)
    assert ends.fired == []


def test_a_reading_taken_while_we_stop_is_discarded(tv, port, clip):
    ends = Ends(port, clip)
    play_to(tv, ends, 3596)
    tv.state = "STOPPED"
    ends.tick()
    read = port.poll

    def stopping():
        info = read()
        port.stop()
        return info
    port.poll = stopping
    ends.tick()
    assert ends.fired == []


def test_the_end_is_reported_to_the_load_that_played_it(tv, port, clip):
    ends = Ends(port, clip)
    later = []
    port.on_media_end = later.append  # wired for the next LOAD, which has not landed
    play_to(tv, ends, 3596)
    tv.state = "STOPPED"
    ends.tick(2)
    assert ends.fired == [str(clip)] and later == []


# -- choosing the port by receiver kind ------------------------------------------------------

def test_kind_of_distinguishes_cast_and_dlna():
    assert receiver_ports.kind_of("192.168.1.9:8009") == "cast"
    assert receiver_ports.kind_of("DLNA · Den TV · 192.168.1.5") == "dlna"
    assert receiver_ports.kind_of("http://192.168.1.5:49152/desc.xml") == "dlna"
    for bad in ("", "tv", "192.168.1.9", "ftp://x:1"):
        with pytest.raises(ValueError):
            receiver_ports.kind_of(bad)


def test_make_receiver_port_cast_and_dlna(tv):
    cast = receiver_ports.make_receiver_port("127.0.0.1:8009")
    assert type(cast).__name__ == "CastReceiverPort"
    renderer = tv.renderer()
    chosen = receiver_ports.make_receiver_port(renderer.key, dlna_by_key={renderer.key: renderer})
    assert isinstance(chosen, dlna_receiver_port.DlnaReceiverPort) and chosen.name == renderer.key
    with pytest.raises(ValueError, match="Scan again"):
        receiver_ports.make_receiver_port(renderer.key, dlna_by_key={})


def test_make_receiver_port_resolves_a_description_url(tv):
    chosen = receiver_ports.make_receiver_port(tv.location)
    assert chosen.renderer.name == "Den TV" and chosen.renderer.supports_rendering_control
