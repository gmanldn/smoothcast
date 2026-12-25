"""PyChromecast 13.1.0 (the declared floor) takes no YouTube timeouts (#9814)."""
import time
from types import SimpleNamespace

import casttube
import requests
from pychromecast import quick_play as quick_play_module
from pychromecast.controllers import youtube

import castctl
import native_youtube
import youtube_captions

VIDEO = "abcdefghijk"


class Controller13:
    def __init__(self):
        self._screen_id = self._session = None

    def start_session_if_none(self):
        if not (self._screen_id and self._session):
            self._screen_id = "screen"
            self._session = casttube.YouTubeSession(screen_id=self._screen_id)

    def play_video(self, video_id):
        self.start_session_if_none()
        self._session.play_video(video_id)


def _floor(monkeypatch):
    posts = []

    def post(url, **kwargs):
        posts.append(kwargs.get("timeout"))
        return SimpleNamespace(
            status_code=200, raise_for_status=lambda: None,
            json=lambda: {"screens": [{"loungeToken": "t"}]},
            content=b'[[0,["c","SID",""]],[1,["S","GSESSION"]]]')

    monkeypatch.setattr(youtube, "YouTubeController", Controller13)
    monkeypatch.setattr(requests, "post", post)
    return posts


def _receiver():
    return SimpleNamespace(register_handler=lambda _c: None, unregister_handler=lambda _c: None)


def test_captions_and_autoplay_posts_are_bounded(monkeypatch):
    posts = _floor(monkeypatch)
    youtube_captions._send_captions(_receiver(), VIDEO, "en")
    youtube_captions._send_autoplay(_receiver())
    assert posts and set(posts) == {youtube_captions.CAPTION_WAIT}


def test_native_launch_is_bounded(monkeypatch):
    posts = _floor(monkeypatch)
    monkeypatch.setattr(quick_play_module, "quick_play",
                        lambda cast, app_name, data: (_ for _ in ()).throw(AssertionError()))
    native_youtube._send(_receiver(), VIDEO)
    assert posts and set(posts) == {5}


def test_reused_connection_is_refreshed_with_the_13_callback_name():
    def update_status(callback_function_param=False):
        callback_function_param({})

    cc = SimpleNamespace(
        wait=lambda timeout: None, status=None, media_controller=SimpleNamespace(status=None),
        socket_client=SimpleNamespace(
            receiver_controller=SimpleNamespace(update_status=update_status), app_namespaces=[]))
    assert castctl._StatusMirror._observe(cc, time.monotonic() + 5, reused=True) is not None
