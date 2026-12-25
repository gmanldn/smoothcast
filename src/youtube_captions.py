"""YouTube app captions: which track to ask for and sending the request (#9530)."""
from __future__ import annotations

import contextlib
import os
import re
import threading
import urllib.parse

import error_log
import native_youtube
import task_runtime

CAPTION_WAIT = 3.0  # under portal_dispatch.OWNER_WAIT_SECONDS (4 s)
LOUNGE_WAIT = 15.0  # longest wait for the request ahead: screen ID (10 s) plus its posts
# Outcomes of a captions request. The TV sends no caption receipt, so "sent" only means
# the lounge took the request.
CAPTIONS_SENT, CAPTIONS_UNCONFIRMED = "sent", "unconfirmed"
CAPTIONS_FAILED, CAPTIONS_BUSY = "failed", "busy"
_captions_in_flight = threading.Lock()  # a late older request must not undo a newer one
_lounge_lock = threading.Lock()  # one lounge request on the wire at a time
_request_lock = threading.Lock()  # guards the two below
_sending: str | None = None  # video of the request being sent
_queued: tuple | None = None  # the newest request made for that video meanwhile
_autoplay_lock = threading.Lock()  # guards the two below
_autoplay_sending = False  # one autoplay sender thread at a time
_autoplay_next: tuple | None = None  # the newest (cast, send) asked meanwhile
TRACK_VIDEOS = 64
_TRACK = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9_-]{1,32})?\Z")
_TRACK_ID = re.compile(r"-[A-Za-z0-9_-]{11}\Z")  # yt-dlp's suffix for a named creator track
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


def _language(tag: str) -> str:
    return _short(tag.split("-")[0].lower())


def known(video: str) -> bool:
    """Whether an exact-video lookup listed any caption track for this video."""
    with _tracks_lock:
        return video in _tracks


def _untranslated(entries: object) -> bool:
    """Speech recognition with no ``tlang``: the video's own words, not a translation."""
    for entry in entries if isinstance(entries, list) else ():
        url = entry.get("url") if isinstance(entry, dict) else None
        if not isinstance(url, str) or len(url) > 8192:
            continue
        try:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)
        except ValueError:
            continue
        if query.get("kind") == ["asr"] and "tlang" not in query:
            return True
    return False


def remember_captions(video: str, info: dict) -> None:
    """Keep the track tags (never URLs) from an exact-video yt-dlp record."""
    creator, auto = info.get("subtitles"), info.get("automatic_captions")
    if not isinstance(creator, dict) or not isinstance(auto, dict):
        return  # not looked up is different from "has none"

    def tags(tracks):
        return tuple(t for t in tracks if isinstance(t, str) and _TRACK.match(t))[:400]

    records = auto
    creator, auto = tags(creator), tags(auto)
    if not creator and not auto:
        return  # an empty or unmatched list is unknown, never proof of no captions
    language = info.get("language")
    language = language if isinstance(language, str) and _TRACK.match(language) else ""
    original = (language or next((t[:-5] for t in auto if t.endswith("-orig")), "")
                or next((t for t in auto if _untranslated(records[t])), ""))
    # Every other automatic track is a machine translation of the original.
    auto = tuple(t for t in auto if original and _language(t.removesuffix("-orig")) == _language(original))
    with _tracks_lock:
        _tracks.pop(video, None)
        _tracks[video] = (original, creator, auto)
        while len(_tracks) > TRACK_VIDEOS:
            del _tracks[next(iter(_tracks))]


def choose_captions(video: str, preferred: object) -> str | None:
    """Track to ask for: the creator's in a preferred language, else the original.

    Machine translations are never chosen. None means no track is known.
    """
    with _tracks_lock:
        found = _tracks.get(video)
    if found is None:
        return None
    original, creator, auto = found

    def match(tracks, wanted):
        wanted = wanted.strip().lower()
        for tag in tracks:
            if tag.lower() == wanted:
                return tag
        return next((t for t in tracks if _language(t) == _language(wanted)), None)

    wishes = preferred if isinstance(preferred, (list, tuple)) else [preferred]
    wishes = [w for w in wishes if isinstance(w, str) and w.strip()] or ["en"]
    plain = tuple(t.removesuffix("-orig") for t in auto)
    for wish in (*wishes, *([original] if original else [])):
        track = match(creator, wish) or match(plain, wish)
        if track:
            break
    else:
        track = next(iter((*creator, *plain)), None)
    return None if track is None else _TRACK_ID.sub("", track)


def _send_captions(cast, video: str, language: str) -> None:
    """The player's own remote-control command; an empty language turns captions off."""
    _post(cast, {"__sc": "setSubtitlesTrack", "_videoId": video, "_languageCode": language})


def _send_autoplay(cast) -> None:
    _post(cast, {"__sc": "setAutoplayMode", "_autoplayMode": "DISABLED"})


@contextlib.contextmanager
def _on_the_wire():
    """The one lounge slot; a stuck request ahead must not hold later threads for good."""
    if not _lounge_lock.acquire(timeout=LOUNGE_WAIT):
        raise TimeoutError("An earlier YouTube request has not finished")
    try:
        yield
    finally:
        _lounge_lock.release()


def _failed(message: str, exc: BaseException) -> None:
    # Never the traceback or the text: a lounge URL carries its SID and gsessionid.
    error_log.log(f"{message} ({type(exc).__name__})", code="cast.backend_failure")


def disable_autoplay(cast, *, send=None) -> None:
    """Ask the TV's YouTube app not to autoplay: off the caller, best-effort, no receipt."""
    global _autoplay_sending, _autoplay_next
    if send is None and os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return  # tests must inject a fake sender
    with _autoplay_lock:
        if _autoplay_sending:
            _autoplay_next = (cast, send)
            return
        _autoplay_sending = True

    def work(_scope) -> None:
        global _autoplay_sending, _autoplay_next
        job = (cast, send)
        while job:
            target, sender = job
            try:
                with _on_the_wire():
                    (sender or _send_autoplay)(target)
            except Exception as exc:  # noqa: BLE001 - the video plays; the queue still takes over at its end
                _failed("YouTube autoplay could not be switched off", exc)
            with _autoplay_lock:
                job, _autoplay_next = _autoplay_next, None
                _autoplay_sending = job is not None

    def not_started() -> None:
        global _autoplay_sending, _autoplay_next
        with _autoplay_lock:
            _autoplay_sending, _autoplay_next = False, None

    try:
        runtime = task_runtime.shared()
        if runtime.spawn_daemon("youtube-autoplay", runtime.scope(), work,
                                thread_name="youtube-autoplay") is None:
            not_started()  # the runtime is shutting down
    except Exception as exc:  # noqa: BLE001 - nothing is sent, and the load stands
        not_started()
        _failed("YouTube autoplay request was not started", exc)


def _post(cast, command: dict) -> None:
    """One command to the playing app's lounge session."""
    from pychromecast.controllers.youtube import YouTubeController

    controller = YouTubeController(timeout=CAPTION_WAIT)
    cast.register_handler(controller)
    try:
        controller.start_session_if_none()
        if not controller._screen_id:  # PyChromecast only logs its 10 s screen ID timeout
            raise TimeoutError("The YouTube app did not give a screen ID")
        session = controller._session
        session._start_session()  # joins the playing session; never replaces its queue
        data = session._format_session_params(command)
        session._do_post(
            "https://www.youtube.com/api/lounge/bc/bind", data={**data, "count": 1},
            headers={"X-YouTube-LoungeId-Token": session._lounge_token}, session_request=True,
            params={"SID": session._sid, "gsessionid": session._gsession_id,
                    "RID": session._rid, "VER": 8, "CVER": 1})
    finally:
        cast.unregister_handler(controller)


def set_captions(cast, video: str, language: str, *, send=None, timeout: float = CAPTION_WAIT,
                 on_sent=None) -> str:
    """Send one captions request and say what is known about it after ``timeout``.

    The request runs off the caller so a slow lounge cannot hold the room. One still
    running is "unconfirmed" (it may yet arrive or fail). A further request for the same
    video is sent after it, newest only, and is also "unconfirmed"; one for another video
    is "busy" and not sent. ``on_sent`` runs, in send order, once the lounge takes it.
    """
    global _sending, _queued
    native_youtube.item(video)
    if send is None and os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return CAPTIONS_FAILED  # tests must inject a fake sender
    with _request_lock:
        if not _captions_in_flight.acquire(blocking=False):
            if video != _sending:
                return CAPTIONS_BUSY
            _queued = (cast, language, send, on_sent)
            return CAPTIONS_UNCONFIRMED
        _sending = video
    failed: list[Exception] = []
    answered = threading.Event()  # the caller's own request, not any queued after it

    def release() -> None:
        global _sending, _queued
        _sending = _queued = None
        _captions_in_flight.release()

    def work() -> None:
        global _queued
        job = (cast, language, send, on_sent)
        try:
            while job:
                target, wanted, sender, taken = job
                try:
                    with _on_the_wire():
                        (sender or _send_captions)(target, video, wanted)
                    if taken:
                        taken()
                except Exception as exc:  # noqa: BLE001 - reported to the room as a refusal
                    if not answered.is_set():
                        failed.append(exc)
                    _failed("YouTube captions request failed", exc)
                answered.set()
                with _request_lock:
                    job, _queued = _queued, None
                    if job is None:
                        release()
        finally:
            if not answered.is_set() or job is not None:  # left early: never keep the slot
                answered.set()
                with _request_lock:
                    release()

    def refused() -> None:
        with _request_lock:
            release()

    try:
        runtime = task_runtime.shared()
        worker = runtime.spawn_daemon("youtube-captions", runtime.scope(), lambda _scope: work(),
                                      thread_name="youtube-captions")
    except RuntimeError:
        refused()
        raise
    if worker is None:  # the runtime is shutting down; nothing was sent
        refused()
        return CAPTIONS_FAILED
    if not answered.wait(timeout):
        return CAPTIONS_UNCONFIRMED
    return CAPTIONS_FAILED if failed else CAPTIONS_SENT
