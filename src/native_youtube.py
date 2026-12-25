"""Canonical queued YouTube identity and exact native-app playback evidence (#7789).

No extraction, download, custom receiver, credentials or ad manipulation here: caption text
for the live transcript is the separate, opt-in ``youtube_transcript`` (#9753).
PyChromecast controls the installed YouTube app using its MDX integration;
not every Cast receiver exposes enough media status to confirm ownership.
"""
from __future__ import annotations

import inspect
import os
import re
import threading
import time


APP = "233637DE"
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}\Z")
ITEM = re.compile(r"sc-youtube:([A-Za-z0-9_-]{11})\Z")
PLAYING = frozenset({"PLAYING", "PAUSED"})
CONFIRM_SECONDS = 25.0
BUFFERING_SECONDS = 600.0  # the whole wait while the TV is still loading our video (#9727)
SILENCE_SECONDS = 60.0  # ...and how long of it may pass without the TV answering


def item(video: str) -> str:
    if not isinstance(video, str) or not VIDEO.fullmatch(video):
        raise ValueError("Invalid YouTube video identity")
    return "sc-youtube:" + video


def video_id(value: object) -> str | None:
    match = ITEM.fullmatch(value) if isinstance(value, str) else None
    return match[1] if match else None


def watch_url(video: str) -> str:
    item(video)  # validate before constructing an external navigation target
    return "https://www.youtube.com/watch?v=" + video


def shown_video(info: dict) -> str:
    """The id or address the app reports as loaded; empty when it reports none."""
    content = info.get("content_id")
    if not isinstance(content, str):
        return ""
    for prefix in ("https://www.youtube.com/watch?v=", "https://youtu.be/"):
        if content.startswith(prefix):
            return content[len(prefix):]
    return content


def session(info: dict | None) -> tuple[str, str, str] | None:
    """Require exact video AND both receiver/media session identities."""
    if not info or info.get("app_id") != APP:
        return None
    content = shown_video(info)
    receiver, media = info.get("receiver_session_id"), info.get("media_session_id")
    if (not VIDEO.fullmatch(content) or not isinstance(receiver, str) or not receiver
            or type(media) not in (int, str) or not str(media)):
        return None
    return content, receiver, str(media)


def fresh_playing(video: str, info: dict | None, baseline: dict | None) -> bool:
    current = session(info)
    return bool(current and current[0] == video and (info or {}).get("player_state") in PLAYING
                and (current != session(baseline) or (baseline or {}).get("player_state") not in PLAYING))


def loading(video: str, info: dict | None) -> bool:
    current = session(info)
    return bool(current and current[0] == video and (info or {}).get("player_state") == "BUFFERING")


def started_since(video: str, info: dict | None, baseline: dict | None) -> bool:
    """Our video on its way or playing, and not what was already there before the send."""
    current = session(info)
    busy = PLAYING | {"BUFFERING"}
    return bool(current and current[0] == video and (info or {}).get("player_state") in busy
                and (current != session(baseline) or (baseline or {}).get("player_state") not in busy))


def ours_to_close(info: dict, video: str, baseline: dict | None, seen) -> bool | None:
    """For a Stop after the send: True close the app, False someone else's, None not yet."""
    shown = shown_video(info) if info.get("app_id") == APP else ""
    if shown and shown not in (video, shown_video(baseline or {})):
        return False  # someone else's video
    if not started_since(video, info, baseline):
        return None
    # Seen loading: only that app session.
    return seen is None or session(info)[:2] == seen[:2]


def _bounded_session(screen_id, timeout: float):
    """casttube's session with a request timeout, which PyChromecast 13 does not set."""
    import requests
    from casttube import YouTubeSession
    from casttube.YouTubeSession import HEADERS

    class Bounded(YouTubeSession):
        def _do_post(self, url, data=None, params=None, headers=None, session_request=False):
            response = requests.post(url, headers={**HEADERS, **(headers or {})}, data=data,
                                     params=params, timeout=timeout)
            if response.status_code in (400, 404) and session_request:
                self._bind()
            response.raise_for_status()
            if session_request:
                self._req_count += 1
            self._rid += 1
            return response

    return Bounded(screen_id=screen_id)


def youtube_controller(timeout: float):
    """A YouTube app controller whose lounge requests give up, on PyChromecast 13 and 14."""
    from pychromecast.controllers.youtube import YouTubeController

    if "timeout" in inspect.signature(YouTubeController).parameters:
        return YouTubeController(timeout=timeout)

    class Bounded(YouTubeController):  # 13.x takes no timeout (#9814)
        def start_session_if_none(self):
            previous = self._session
            super().start_session_if_none()
            if self._session is not previous:
                self._session = _bounded_session(self._screen_id, timeout)

    return Bounded()


def _send(cast, video: str) -> None:
    from pychromecast.quick_play import quick_play

    if "timeout" in inspect.signature(quick_play).parameters:
        quick_play(cast, "youtube", {"media_id": video}, timeout=5)
        return
    controller = youtube_controller(5)  # 13.x quick_play takes no timeout
    cast.register_handler(controller)
    try:
        controller.play_video(video)
    finally:
        cast.unregister_handler(controller)


def launch(cast, video: str, read, cancelled=None, *, send=None, clock=time.monotonic,
           wait=None) -> dict | None:
    """Request the native app and wait for fresh matching playback, not app launch."""
    item(video)
    if send is None and os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return None  # tests must inject a fake sender, even for a loopback Cast
    event = cancelled if cancelled is not None else threading.Event()
    if event.is_set():
        return None
    initial = read()
    baseline = dict(initial) if initial is not None else None
    if event.is_set():
        return None
    # Told before the send: one that raises may still have arrived.
    getattr(read, "sending", lambda _baseline: None)(baseline)
    (send or _send)(cast, video)
    started = heard = clock()
    wait = wait or event.wait
    buffering = False
    while not event.is_set():
        try:
            info = read()
        except Exception:  # noqa: BLE001 - a dropped read while buffering; re-raised otherwise
            if not buffering:
                raise
            info = None
        if fresh_playing(video, info, baseline) and not event.is_set():
            return dict(info)
        # A TV still buffering our video is not a refusal: giving up loads over it (#9699).
        # A dropped status read is not one either: keep what the TV last said.
        if (info or {}).get("app_id") is not None:
            heard = clock()
            buffering = loading(video, info)
        limit = BUFFERING_SECONDS if buffering else CONFIRM_SECONDS
        left = started + limit - clock()
        if buffering:
            left = min(left, heard + SILENCE_SECONDS - clock())
        if left <= 0 or wait(min(0.25, left)):
            break
    return None
