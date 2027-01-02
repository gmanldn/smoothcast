"""#10658: the room stops saying "playing" when the TV is idle, even if its last message was lost.

A TV reports the end of a film once. Everything here runs over the real loopback CASTV2
stack against the fake TV, which ends quietly and then only answers what it is asked."""
import contextlib
import pathlib
import socket
from types import SimpleNamespace

import pytest

import cast_receiver_external
import cast_receiver_port
import castctl
import headless_owner as ho
import headless_portal as hp
import receiver_watch as rw
from cast_portal_queue import portal_queue_id
from fakecast import FakeCastReceiver
from fakecast.receiver import NS_MEDIA
from test_fakecast_protocol import wait_for
from test_link_cast_now import TARGET, Session as People, deliver_for

FILM = "/tmp/synthetic-film.mp4"
WAIT = 30.0


class Stream:
    """The engine's session, without an encoder: it loads one URL on the TV."""

    mode, used_software_fallback, ffmpeg, state = "transcode", False, None, None
    loads = 0

    def start_transcode(self, info, start, device=None, **_kwargs):
        Stream.loads += 1
        url = f"http://127.0.0.1:9/film-{Stream.loads}.mp4"
        assert self.on_receiver_load(url)
        assert castctl.command(device, "cast", url)[0]
        self.state = SimpleNamespace(file=str(info.path), offset=0.0, speed=1.0, duration=100.0,
                                     mode="transcode", stream_url=url, device=device)

    def stop(self, device, *, send_stop=True):
        return castctl.command(device, "stop")[0] if send_stop else True

    def progress(self):
        return SimpleNamespace(out_time=50.0, done=False)


@pytest.fixture
def home(monkeypatch):
    previous = castctl._backend
    monkeypatch.setattr(castctl, "_backend", previous)  # the port installs its own
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path, *_a, **_k:
                        cast_receiver_port.streamer.MediaInfo(path=pathlib.Path(path), duration=100.0))
    monkeypatch.setattr(cast_receiver_port.reliability_metrics, "append", lambda *_a, **_k: None)
    monkeypatch.setattr(rw, "NO_MEDIA_S", 0.3, raising=False)
    monkeypatch.setattr(cast_receiver_external, "EXTERNAL_ASK", 0.05, raising=False)
    with FakeCastReceiver(advertise=False) as tv:
        port = cast_receiver_port.CastReceiverPort(f"{tv.host}:{tv.port}", session_factory=Stream)
        owner = ho.HeadlessOwner(port=port, spawn=ho.run_in_thread,
                                 status=lambda on_event: rw.ReceiverStatus(on_event, ask_interval=0.05))
        host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
        host._portal = SimpleNamespace(server=People("adder", "clicker", "guest"))
        host._portal_upload_path = lambda payload: payload["path"]
        host._portal_upload_target = lambda: {"target_id": TARGET, "active": False}
        try:
            yield SimpleNamespace(tv=tv, port=port, owner=owner, host=host)
        finally:
            owner.begin_shutdown()
            owner.detach()
            port.close_idle()


def ends_quietly(tv):
    """The film is over and the TV's one message about it is lost; asked, it has no media."""
    def answer(client, request, _data):
        tv._send(client, request, NS_MEDIA, {"type": "MEDIA_STATUS", "status": []})
    tv._media_command = answer


def other_app_plays(home):
    with home.tv._lock:
        home.tv._app_id, home.tv._media_state = "233637DE", "PLAYING"
        home.tv._content_id, home.tv._current_time = "someone-elses", 5.0
    assert wait_for(lambda: (home.host.external_watch.tick(), home.owner.external.active())[1], WAIT)


def press_play(home):
    home.host._enqueue([FILM])
    home.host._portal_handle("queue_play", {
        "id": portal_queue_id(FILM), "_portal_auth_key": "guest", "cast_target": TARGET})


def start(home, how):
    if how == "a finished download":
        deliver_for(home.host, FILM, adder="adder", clicker="clicker")
    elif how.startswith("an upload"):
        home.host._portal_handle("cast_upload", {
            "path": FILM, "name": "film.mp4", "upload_id": "u" * 32, "early": how.endswith("arriving"),
            "cast_target": TARGET, "_portal_source": "upload", "_portal_auth_key": "guest"})
    else:
        if how == "after another app":
            other_app_plays(home)
        press_play(home)
    assert wait_for(lambda: not home.owner.loading() and home.owner._status.watch.playing_ours, WAIT)
    home.host.external_watch.tick()  # the daemon observes every second
    assert home.host.status()["state"] == "PLAYING" and not home.owner.external.active()


def drop_connection(tv):
    with tv._lock:
        clients = list(tv._clients)
    for client in clients:
        with contextlib.suppress(OSError):
            client.shutdown(socket.SHUT_RDWR)


def ends_while_unreachable(tv):
    """The connection drops, and the film is over by the time we are back."""
    tv._media_status = lambda *_args, **_kwargs: {}
    ends_quietly(tv)
    drop_connection(tv)


@pytest.mark.parametrize("ends", [ends_quietly, ends_while_unreachable])
@pytest.mark.parametrize("how", ["a finished download", "a guest's cast", "an upload",
                                 "an upload still arriving", "after another app"])
def test_a_missed_end_clears_playing(home, how, ends):
    start(home, how)
    ends(home.tv)
    assert wait_for(lambda: home.owner.room.snapshot()["playback"]["status"] == "idle", WAIT), "stuck on playing"
    home.host.external_watch.tick()
    assert home.host.status()["state"] == "IDLE" and home.host.now_playing is None
    assert home.owner.recovery_offer() is None  # nothing restarts by itself or is offered


def test_another_apps_quiet_end_clears_its_card(home):
    other_app_plays(home)
    ends_quietly(home.tv)
    assert wait_for(lambda: (home.host.external_watch.tick(), not home.owner.external.active())[1], WAIT)
    assert home.port.view()["active"] is False  # the cast confirmation no longer says it is busy


def test_one_empty_answer_while_the_film_plays_changes_nothing(home, monkeypatch):
    monkeypatch.setattr(rw, "NO_MEDIA_S", 30.0)
    start(home, "a guest's cast")
    seen = []
    home.owner._status.observe_samples(lambda info, active: seen.append(active))
    for _ in range(4):
        home.tv.emit_empty_media_status()
    seen.clear()
    assert wait_for(lambda: True in seen, WAIT)  # asked again, it says PLAYING
    assert home.owner.room.snapshot()["playback"]["status"] == "playing"
    assert home.owner._status.watch._no_media is None


def test_a_dropped_connection_while_the_film_plays_changes_nothing(home):
    """The library blanks its own status when the connection goes; that is not the TV's answer."""
    start(home, "a guest's cast")
    watch, seen = home.owner._status.watch, []
    home.owner._status.observe_samples(lambda info, active: seen.append(active))
    for _ in range(3):
        with home.tv._lock:
            before = set(home.tv._clients)
        drop_connection(home.tv)
        assert wait_for(lambda: set(home.tv._clients) - before, WAIT)
        seen.clear()
        assert wait_for(lambda: True in seen, WAIT)  # back, and it says PLAYING
        assert watch._no_media is None
    assert home.owner.room.snapshot()["playback"]["status"] == "playing"


def test_no_media_while_a_new_film_is_prepared_is_not_an_end():
    """Preparing can outlast the limit; only a stream the TV confirmed can go missing."""
    now, events = [0.0], []
    watch = rw.ReceiverWatch(events.append, clock=lambda: now[0])

    def empty():  # what the backend publishes for an answer without media
        return {"app_id": "CC1AD845", "player_state": "UNKNOWN",
                "media_absent": True, "status_stamp": now[0]}

    playing = {"app_id": "CC1AD845", "player_state": "PLAYING", "content_id": "http://tv/1.mp4"}

    def play(generation, url):
        watch.arm(FILM, generation=generation, require_content_identity=True)
        for _ in range(30):  # converting: nothing is loaded yet
            now[0] += 5
            watch.feed(empty())
        watch.bind_content(url, generation=generation)
        for _ in range(30):  # loading: the TV has not shown it yet
            now[0] += 5
            watch.feed(empty())
        watch.feed({**playing, "content_id": url})

    play(1, "http://tv/1.mp4")
    now[0] += 5
    watch.feed(empty())
    play(2, "http://tv/2.mp4")  # a seek or the next film starts clean
    assert events == []
    for _ in range(4):
        now[0] += 5
        watch.feed(empty())
    assert [(e.kind, e.generation) for e in events] == [(rw.LOST, 2)]
