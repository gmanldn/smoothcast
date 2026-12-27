"""A TV still buffering our YouTube video is waited for, within a bound (#9699)."""
import functools
import threading
import time

import pytest

import cast_receiver_port
import headless_owner
import headless_portal
import native_youtube as yt

VIDEO, OTHER = "abcdefghijk", "ABCDEFGHIJK"


def _info(state, video=VIDEO, app=yt.APP):
    return {"app_id": app, "content_id": video, "receiver_session_id": "r1",
            "media_session_id": 1, "player_state": state}


def _launch(after_send, cancel_at=None):
    """Run ``launch`` on a fake clock; ``after_send(seconds)`` is what the TV says."""
    now, reads, event = [0.0], [], threading.Event()

    def read():
        reads.append(now[0])
        return None if len(reads) == 1 else after_send(now[0])  # the first is the baseline

    def wait(seconds):
        now[0] += max(seconds, 0.25)
        if cancel_at is not None and now[0] >= cancel_at:
            event.set()
        return event.is_set()

    return yt.launch("tv", VIDEO, read, event, send=lambda *_: None,
                     clock=lambda: now[0], wait=wait), now[0], reads


@pytest.mark.parametrize("playing_at, confirmed", [(40.0, True), (10_000.0, False)])
def test_buffering_past_the_confirm_window(playing_at, confirmed):
    result, ended, _ = _launch(lambda t: _info("PLAYING" if t >= playing_at else "BUFFERING"))
    assert bool(result) is confirmed
    assert ended == (playing_at if confirmed else yt.BUFFERING_SECONDS)


def test_cancel_ends_the_long_wait_at_once():
    result, ended, reads = _launch(lambda t: _info("BUFFERING"), cancel_at=30.0)
    assert result is None and ended == 30.0 and reads[-1] < 30.0


@pytest.mark.parametrize("then", [_info("BUFFERING", OTHER), _info("PLAYING", OTHER),
                                  _info("BUFFERING", app="CC1AD845"), _info("IDLE")])
def test_a_tv_no_longer_loading_our_video_is_not_waited_for(then):
    result, ended, _ = _launch(lambda t: then if t >= 30.0 else _info("BUFFERING"))
    assert result is None and ended == 30.0


@pytest.mark.parametrize("dropped", [None, {}, OSError("status timed out")])
def test_a_dropped_status_read_does_not_end_the_long_wait(dropped):
    def tv(t):
        if t == 30.0:
            if isinstance(dropped, Exception):
                raise dropped
            return dropped
        return _info("PLAYING" if t >= 40.0 else "BUFFERING")

    result, ended, _ = _launch(tv)
    assert result and ended == 40.0


def _until(ready):
    deadline = time.monotonic() + 5
    while not ready():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _room(monkeypatch):
    """A real owner and Cast port over a fake TV that buffers whatever it is sent."""
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    tv, sent, quits = [None], [], []

    def send(cast, video):
        sent.append(video)
        tv[0] = _info("BUFFERING", video)

    class Cast:
        def quit_app(self):
            quits.append(tv[0]["content_id"])

    port._device, port._cast = "tv", Cast()
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: tv[0])
    monkeypatch.setattr(yt, "launch", functools.partial(yt.launch, send=send))
    owner = headless_owner.HeadlessOwner(
        port=port, spawn=lambda work: threading.Thread(target=work, daemon=True).start())
    return owner, port, tv, sent, quits


@pytest.mark.parametrize("surface", ["portal", "mpris"])
def test_next_then_stop_work_during_the_wait(monkeypatch, surface):
    owner, port, _, sent, quits = _room(monkeypatch)
    host = headless_portal.HeadlessPortalHost(owner, cfg={"portal_link_youtube": True}, save=lambda _: None)
    monkeypatch.setattr(host, "_publish_portal_status", lambda: None)
    for video in (VIDEO, OTHER):
        assert owner.handle("queue.add", {"media": yt.item(video)})["accepted"]
    assert owner.handle("play", {"media": yt.item(VIDEO)})["accepted"]
    _until(port.youtube_buffering)
    if surface == "portal":
        host.on_next()  # raises when refused
    else:
        assert owner.step(1)["accepted"]
    _until(lambda: sent == [VIDEO, OTHER] and port.youtube_buffering())
    assert owner.handle("stop", {})["accepted"]
    _until(lambda: not owner.loading())
    assert quits == [OTHER]  # what we sent is not left to start on the TV
    assert owner.snapshot()["playback"]["owner"] is None and sent == [VIDEO, OTHER]


def test_another_cast_during_the_wait_is_neither_stopped_nor_loaded_over(monkeypatch):
    owner, port, tv, _, quits = _room(monkeypatch)
    assert owner.handle("play", {"media": yt.item(VIDEO)})["accepted"]
    _until(port.youtube_buffering)
    tv[0] = _info("PLAYING", OTHER)
    assert port.taken_over()
    assert not port.stop_buffering_youtube() and quits == []
    owner.handle("stop", {})
    _until(lambda: not owner.loading())
    assert quits == []
