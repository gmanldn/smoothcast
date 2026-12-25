"""Canonical queued YouTube identity and exact native-app playback evidence (#7789).

No extraction, download, custom receiver, credentials or ad manipulation.
PyChromecast controls the installed YouTube app using its MDX integration;
not every Cast receiver exposes enough media status to confirm ownership.
"""
from __future__ import annotations

import os
import re
import threading
import time

import error_log
import task_runtime

APP = "233637DE"
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}\Z")
ITEM = re.compile(r"sc-youtube:([A-Za-z0-9_-]{11})\Z")
PLAYING = frozenset({"PLAYING", "PAUSED"})
CONFIRM_SECONDS = 25.0
CAPTION_WAIT = 3.0  # under portal_dispatch.OWNER_WAIT_SECONDS (4 s)
# Captions outcomes. The TV sends no receipt, so "sent" only means the lounge took it.
CAPTIONS_SENT, CAPTIONS_UNCONFIRMED, CAPTIONS_FAILED, CAPTIONS_BUSY = "sent", "unconfirmed", "failed", "busy"
_captions_in_flight = threading.Lock()  # a late older request must not undo a newer one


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


def _send(cast, video: str) -> None:
    from pychromecast.quick_play import quick_play

    quick_play(cast, "youtube", {"media_id": video}, timeout=5)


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
    (send or _send)(cast, video)
    deadline = clock() + CONFIRM_SECONDS
    wait = wait or event.wait
    while not event.is_set() and clock() < deadline:
        info = read()
        if fresh_playing(video, info, baseline) and not event.is_set():
            return dict(info)
        if wait(min(0.25, max(0.0, deadline - clock()))):
            break
    return None


def caption_language(preferred: object) -> str:
    """Two-letter code for the player: the room's first preferred language, else English."""
    first = preferred[0] if isinstance(preferred, (list, tuple)) and preferred else preferred
    code = first.strip().lower().split("-")[0] if isinstance(first, str) else ""
    code = {"eng": "en", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "spa": "es",
            "ita": "it", "por": "pt", "dut": "nl", "nld": "nl", "jpn": "ja", "chi": "zh",
            "zho": "zh", "kor": "ko", "rus": "ru"}.get(code, code)
    return code if len(code) == 2 and code.isalpha() else "en"


def _send_captions(cast, video: str, language: str) -> None:
    """The player's own remote-control command; an empty language turns captions off."""
    from pychromecast.controllers.youtube import YouTubeController

    controller = YouTubeController(timeout=CAPTION_WAIT)
    cast.register_handler(controller)
    try:
        controller.start_session_if_none()
        if not controller._screen_id:  # PyChromecast only logs its 10 s screen ID timeout
            raise TimeoutError("The YouTube app did not give a screen ID")
        session = controller._session
        session._start_session()  # joins the playing session; never replaces its queue
        data = session._format_session_params(
            {"__sc": "setSubtitlesTrack", "_videoId": video, "_languageCode": language})
        session._do_post(
            "https://www.youtube.com/api/lounge/bc/bind", data={**data, "count": 1},
            headers={"X-YouTube-LoungeId-Token": session._lounge_token}, session_request=True,
            params={"SID": session._sid, "gsessionid": session._gsession_id,
                    "RID": session._rid, "VER": 8, "CVER": 1})
    finally:
        cast.unregister_handler(controller)


def set_captions(cast, video: str, language: str, *, send=None, timeout: float = CAPTION_WAIT) -> str:
    """Send one captions request and say what is known about it after ``timeout``.

    The request runs off the caller so a slow lounge cannot hold the room. One still
    running is "unconfirmed" (it may yet arrive or fail), and until it ends a further
    request is "busy" and not sent.
    """
    item(video)
    if send is None and os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return CAPTIONS_FAILED  # tests must inject a fake sender
    if not _captions_in_flight.acquire(blocking=False):
        return CAPTIONS_BUSY
    failed: list[Exception] = []

    def work() -> None:
        try:
            (send or _send_captions)(cast, video, language)
        except Exception as exc:  # noqa: BLE001 - reported to the room as a refusal
            failed.append(exc)
            error_log.log("YouTube captions request failed", exc_info=True, code="cast.backend_failure")
        finally:
            _captions_in_flight.release()

    try:
        runtime = task_runtime.shared()
        worker = runtime.spawn_daemon("youtube-captions", runtime.scope(), lambda _scope: work(),
                                      thread_name="youtube-captions")
    except RuntimeError:
        _captions_in_flight.release()
        raise
    if worker is None:  # the runtime is shutting down; nothing was sent
        _captions_in_flight.release()
        return CAPTIONS_FAILED
    worker.join(timeout)
    if worker.is_alive():
        return CAPTIONS_UNCONFIRMED
    return CAPTIONS_FAILED if failed else CAPTIONS_SENT


END_WINDOW = 10.0  # within this of its end, an idle or restarted video has finished
# Another video this close to our end is the app's up-next; earlier it is a person's pick.
PICK_WINDOW = 5.0
SLACK = 3.0
# Without a catalogue length, a clip this short is taken for an advert: unskippable
# ones run 30 s at most, and advancing on one would cut off the video behind it.
ADVERT_CEILING = 60.0
# A TV length this close to the catalogue's is the video itself, listed a little off.
LENGTH_DRIFT = 0.15


def _seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e9:
        return None
    return float(value)


class Playhead:
    """Where our own video has got to, to tell the app's up-next from a person's pick.

    The app reports an advert under the video's own id with the advert's length, so
    the video has ended only at the end of a length credibly its own: one close to
    the catalogue's, or with no catalogue length one longer than an advert."""

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.known = self.length = self.clip = self.position = self._seen = None
        self._at, self._playing, self._paused = 0.0, False, False

    def note(self, seconds: float) -> None:
        self.known = _seconds(seconds) or self.known

    def _now_at(self) -> float | None:
        if self.position is None or not self._playing:
            return self.position
        return self.position + max(0.0, self.clock() - self._at)

    def _own(self, length: float) -> bool:
        if not self.known:
            return length > ADVERT_CEILING
        drift = abs(length - self.known)
        return drift <= SLACK or (length > ADVERT_CEILING and drift <= self.known * LENGTH_DRIFT)

    def short_clip(self, info: dict) -> bool:
        """No catalogue length, and too short to tell from an advert."""
        length = _seconds(info.get("duration")) or self.clip
        return bool(not self.known and length and length <= ADVERT_CEILING)

    def advert(self, info: dict) -> bool:
        """This status's length is not the video's."""
        length, position = _seconds(info.get("duration")) or None, _seconds(info.get("current_time"))
        if length is None or (position is not None and position > length + SLACK):
            return False  # no length, or one that playback has already passed
        if self.known:
            return not self._own(length)
        reached = self._now_at()  # without a catalogue length only a mid-roll is certain
        return bool(self.length and length < self.length - SLACK
                    and reached is not None and reached > length + SLACK)

    def observe(self, info: dict) -> None:
        position, state = _seconds(info.get("current_time")), info.get("player_state")
        stamp = info.get("status_stamp")
        if stamp is not None:  # a redelivered status says nothing new
            if (stamp, position, state) == self._seen:
                return
            self._seen = (stamp, position, state)
        reached = self._now_at()
        self.clip = _seconds(info.get("duration")) or self.clip
        if self.advert(info):
            self.position, self._playing = reached, False  # the video is waiting
            return
        self.length = _seconds(info.get("duration")) or self.length
        if position is None or (state == "BUFFERING" and reached is not None and position < reached):
            position = reached  # a buffering app briefly reports zero
        self.position = position
        self._at, self._playing = self.clock(), state == "PLAYING"
        self._paused = state == "PAUSED"

    def ran_out(self) -> bool:
        """Another video now can be the app's up-next: ours was all but over, and was
        not left paused short of its end."""
        return self.ended(PICK_WINDOW) and (not self._paused or self.ended(SLACK))

    def ended(self, within: float = END_WINDOW) -> bool:
        reached = self._now_at()
        # The TV's own length beats a catalogue that is a little off or missing.
        end = self.length if self.length and self._own(self.length) else self.known
        return bool(end and reached is not None and reached >= end - within)
