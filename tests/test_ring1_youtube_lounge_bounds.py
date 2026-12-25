"""#9794 lounge requests are bounded, one autoplay sender, no lounge IDs in the log."""
import threading

import pytest
import requests
from pychromecast.controllers import youtube as lounge

import youtube_captions

SECRET = "https://www.youtube.com/api/lounge/bc/bind?SID=sid-secret&gsessionid=g-secret"


@pytest.fixture
def logged(monkeypatch):
    lines, seen = [], threading.Event()

    def log(message, *args, **kwargs):
        lines.append((message, args, kwargs))
        seen.set()

    monkeypatch.setattr(youtube_captions.error_log, "log", log)
    return lines, seen


def _refuse(*_args):
    raise requests.HTTPError("400 Client Error for url: " + SECRET)


def _only_the_type(logged):
    lines, seen = logged
    assert seen.wait(5.0)
    message, args, kwargs = lines[0]
    assert "secret" not in repr((message, args, kwargs)) and not kwargs.get("exc_info")
    return message


def test_a_failed_autoplay_logs_only_the_exception_type(logged):
    youtube_captions.disable_autoplay(object(), send=_refuse)
    assert "HTTPError" in _only_the_type(logged)


def test_a_failed_captions_send_logs_only_the_exception_type(logged):
    assert youtube_captions.set_captions(object(), "dQw4w9WgXcQ", "en", send=_refuse) == "failed"
    assert "HTTPError" in _only_the_type(logged)


def test_a_stuck_lounge_request_does_not_hold_the_next_for_good(logged, monkeypatch):
    monkeypatch.setattr(youtube_captions, "LOUNGE_WAIT", 0.05)
    sent = []
    assert youtube_captions._lounge_lock.acquire(timeout=5.0)
    try:
        youtube_captions.disable_autoplay(object(), send=sent.append)
        assert logged[1].wait(5.0)
    finally:
        youtube_captions._lounge_lock.release()
    assert sent == [] and "TimeoutError" in logged[0][0][0]


def test_only_one_autoplay_sender_runs_and_the_newest_tv_is_sent_next():
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    sent, threads = [], set()

    def send(cast):
        sent.append(cast)
        threads.add(threading.get_ident())
        entered.set()
        assert release.wait(5.0)
        if cast == "newest":
            done.set()

    youtube_captions.disable_autoplay("first", send=send)
    assert entered.wait(5.0)
    youtube_captions.disable_autoplay("older", send=send)
    youtube_captions.disable_autoplay("newest", send=send)
    release.set()
    assert done.wait(5.0)
    assert sent == ["first", "newest"] and len(threads) == 1


def test_every_lounge_post_has_a_timeout(monkeypatch):
    """PyChromecast's session supplies it; casttube's own would not."""
    timeouts = []

    def post(_url, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        raise requests.Timeout()

    monkeypatch.setattr(requests, "post", post)
    controller = lounge.YouTubeController(timeout=youtube_captions.CAPTION_WAIT)
    monkeypatch.setattr(controller, "update_screen_id", lambda: setattr(controller, "_screen_id", "s"))
    controller.start_session_if_none()
    for call in (controller._session._start_session,
                 lambda: controller._session._do_post("https://example.invalid", session_request=True)):
        with pytest.raises(requests.Timeout):
            call()
    assert timeouts == [youtube_captions.CAPTION_WAIT] * 2
