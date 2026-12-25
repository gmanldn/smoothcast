"""SmoothCast switches the TV's YouTube autoplay off after a confirmed load (#9756)."""
from __future__ import annotations

import threading
from types import SimpleNamespace

from pychromecast.controllers import youtube as lounge

import cast_receiver_port
import native_youtube as yt
import youtube_captions
from test_ring1_native_youtube import ITEM, status


def test_the_autoplay_request_is_posted_to_the_playing_session(monkeypatch):
    posts, handlers, sent = [], [], threading.Event()

    class Session:
        _lounge_token = _sid = _gsession_id = _rid = "x"

        def _start_session(self):
            pass

        def _format_session_params(self, params):
            return {"req0_" + key: value for key, value in params.items()}

        def _do_post(self, url, **kwargs):
            posts.append(kwargs["data"])
            sent.set()

    class Controller:
        _screen_id, _session = "screen", Session()

        def __init__(self, **kwargs):
            pass

        def start_session_if_none(self):
            pass

    monkeypatch.setattr(lounge, "YouTubeController", Controller)
    cast = SimpleNamespace(register_handler=handlers.append, unregister_handler=handlers.remove)
    youtube_captions.disable_autoplay(cast, send=youtube_captions._send_autoplay)
    assert sent.wait(5.0)
    assert posts == [{"req0___sc": "setAutoplayMode", "req0__autoplayMode": "DISABLED", "count": 1}]


def test_tests_never_reach_the_lounge_without_a_fake_sender(monkeypatch):
    started = []
    monkeypatch.setattr(youtube_captions.task_runtime, "shared", lambda: started.append(True))
    youtube_captions.disable_autoplay(object())
    assert not started


def test_a_worker_that_cannot_start_does_not_raise(monkeypatch):
    def broken():
        raise OSError("no threads")

    monkeypatch.setattr(youtube_captions.task_runtime, "shared", broken)
    youtube_captions.disable_autoplay(object(), send=lambda cast: None)


def test_a_failed_autoplay_send_does_not_fail_the_load(monkeypatch):
    tried = threading.Event()
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:8009")
    port._device = "tv"
    monkeypatch.setattr(port, "_connect", lambda: "tv")
    monkeypatch.setattr(port, "_own_backend", lambda _: lambda *a, **k: status())
    monkeypatch.setattr(yt, "launch", lambda cast, video, read, cancel: read())

    def refuse(cast):
        tried.set()
        raise OSError("lounge refused")

    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT")  # the launch above is faked
    monkeypatch.setattr(youtube_captions, "_send_autoplay", refuse)
    assert port.load(ITEM)
    assert tried.wait(5.0)
