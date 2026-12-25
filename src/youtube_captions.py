"""YouTube app captions: which track to ask for and sending the request (#9530)."""
from __future__ import annotations

import os
import re
import threading

import error_log
import native_youtube
import task_runtime

CAPTION_WAIT = 3.0  # under portal_dispatch.OWNER_WAIT_SECONDS (4 s)
# Outcomes of a captions request. The TV sends no caption receipt, so "sent" only means
# the lounge took the request.
CAPTIONS_SENT, CAPTIONS_UNCONFIRMED = "sent", "unconfirmed"
CAPTIONS_FAILED, CAPTIONS_BUSY = "failed", "busy"
CAPTIONS_NONE = "none"  # the exact-video lookup listed no caption track
_captions_in_flight = threading.Lock()  # a late older request must not undo a newer one
TRACK_VIDEOS = 64
_TRACK = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8}){0,3}\Z")
_tracks: dict[str, tuple[str, tuple, tuple]] = {}  # video -> original, creator, auto
_tracks_lock = threading.Lock()


def caption_language(preferred: object) -> str:
    """Two-letter code for the player: the room's first preferred language, else English."""
    first = preferred[0] if isinstance(preferred, (list, tuple)) and preferred else preferred
    code = first.strip().lower().split("-")[0] if isinstance(first, str) else ""
    code = _short(code)
    return code if len(code) == 2 and code.isalpha() else "en"


def _short(code: str) -> str:
    return {"eng": "en", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "spa": "es",
            "ita": "it", "por": "pt", "dut": "nl", "nld": "nl", "jpn": "ja", "chi": "zh",
            "zho": "zh", "kor": "ko", "rus": "ru"}.get(code, code)


def remember_captions(video: str, info: dict) -> None:
    """Keep the track tags (never URLs) from an exact-video yt-dlp record."""
    creator, auto = info.get("subtitles"), info.get("automatic_captions")
    if not isinstance(creator, dict) or not isinstance(auto, dict):
        return  # not looked up is different from "has none"

    def tags(tracks):
        return tuple(t for t in tracks if isinstance(t, str) and _TRACK.match(t))[:400]

    language = info.get("language")
    language = language if isinstance(language, str) and _TRACK.match(language) else ""
    original = language or next((t[:-5] for t in tags(auto) if t.endswith("-orig")), "")
    with _tracks_lock:
        _tracks.pop(video, None)
        _tracks[video] = (original, tags(creator), tags(auto))
        while len(_tracks) > TRACK_VIDEOS:
            del _tracks[next(iter(_tracks))]


def choose_captions(video: str, preferred: object) -> str | None:
    """Track to ask for: creator then automatic in a preferred language, else the original.

    "" means the video lists no captions; None means its tracks were never looked up.
    """
    with _tracks_lock:
        found = _tracks.get(video)
    if found is None:
        return None
    original, creator, auto = found

    def match(tracks, wanted):
        wanted = wanted.strip().lower()
        code = _short(wanted.split("-")[0])
        for tag in tracks:
            if tag.lower() == wanted:
                return tag
        return next((t for t in tracks if not t.endswith("-orig")
                     and _short(t.split("-")[0].lower()) == code), None)

    wishes = preferred if isinstance(preferred, (list, tuple)) else [preferred]
    wishes = [w for w in wishes if isinstance(w, str) and w.strip()] or ["en"]
    for wish in (*wishes, *([original] if original else [])):
        track = match(creator, wish) or match(auto, wish)
        if track:
            return track
    return next(iter((*creator, *auto)), "").removesuffix("-orig")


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
    native_youtube.item(video)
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
