"""Opt-in "Show on TV" for speech-recognised captions (#8530). GTK-free.

The cues so far become a subtitle file, burned in through the ordinary subtitle
restart. A restart is visible, so there is one when the transcript is ``LEAD``
seconds ahead or complete, and another only when the captions on the TV are about
to run out. It is driven by the status polls of the
host's room page. The opt-in belongs to one cast: a Stop or another cast ends it.
"""
from __future__ import annotations

import hashlib
import pathlib
import threading
import time

import error_log
import paths
import store

LEAD = 600.0  # seconds of captions a restart must add before the transcript is complete
EDGE = 15.0  # refresh this close to the end of what the TV was given
REREAD = 10.0  # seconds before asking a TV that was not playing our stream's picture again
UNSUPPORTED = "This stream cannot have captions burned into it."
CHANGED = "The TV's subtitles are no longer the generated ones, so SmoothCast stopped updating them."
RECHOSEN = "You changed the subtitles, so SmoothCast will not put the generated ones on the TV."
STOPPED = "The transcript stopped early, so SmoothCast will not update the TV's captions."
NOTHING = "No speech was recognised, so nothing was sent to the TV."
TAKEN = "The TV is no longer playing this film from SmoothCast, so no captions were sent to it."
BURN_FAILED = "The captions could not be added to the picture, so the film carries on without them."
WAITING = "Waiting for the TV to be playing this film before adding captions."
NEW_CAST = "That cast has ended, so SmoothCast will not update the TV's captions."


def _stamp(seconds: float) -> str:
    total = int(round(seconds * 1000))
    hours, total = divmod(total, 3_600_000)
    minutes, total = divmod(total, 60_000)
    return f"{hours:02}:{minutes:02}:{total // 1000:02},{total % 1000:03}"


def _clock(seconds: float) -> str:
    return _stamp(seconds)[:8]


def srt(cues) -> str:
    """Cues in film time as SubRip; markup characters are dropped, never interpreted."""
    plain = str.maketrans("", "", "<>{}\\")
    return "".join(f"{n}\n{_stamp(c.start)} --> {_stamp(c.end)}\n{c.text.translate(plain)}\n\n"
                   for n, c in enumerate((c for c in cues if c.text), 1))


def folder() -> pathlib.Path:
    return paths.data_dir() / "speech-captions"


def write(cues, item: str) -> pathlib.Path:
    """Replace any earlier transcript file with this one, atomically and private."""
    target = folder()
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Named for the film, so one film can never be given another's captions.
    path = target / f"{hashlib.sha256(item.encode('utf-8', 'surrogateescape')).hexdigest()[:16]}.srt"
    store.replace_bytes(path, srt(cues).encode("utf-8"), durable=False)
    for old in target.glob("*.srt"):
        if old != path:
            old.unlink(missing_ok=True)
    return path


def sweep() -> None:
    """Remove files a run that was killed left behind."""
    try:
        for pattern in ("*.srt", "*.tmp"):
            for old in folder().glob(pattern):
                old.unlink(missing_ok=True)
    except OSError:
        error_log.log("Generated captions could not be removed", exc_info=True,
                      code="cast.backend_failure")


class _Job:
    def __init__(self, item: str, session: int) -> None:
        self.item, self.session = item, session
        self.read_after = 0.0  # monotonic time of the next allowed TV read
        self.given: float | None = None  # film time the TV's latest file reaches
        self.chosen: object = None  # the subtitles showing when asked


class TvCaptions:
    """One opt-in. ``reset`` only swaps references, so the engine may call it under its lock."""

    def __init__(self) -> None:
        self._job: _Job | None = None
        self._note = ""
        self._path: pathlib.Path | None = None
        self._busy = threading.Lock()

    def reset(self, *, discard: bool = False) -> None:
        self._job, self._note = None, ""
        if discard and self._path is not None:
            path, self._path = self._path, None
            try:
                path.unlink(missing_ok=True)
            except OSError:
                error_log.log("Generated captions could not be removed", exc_info=True,
                              code="cast.backend_failure")

    def cancel(self) -> None:
        """Stop updating. Captions already burned in stay until changed in the subtitle picker."""
        self._end("SmoothCast will not update the TV's captions. Turn them off under subtitles.")

    @property
    def wanted(self) -> bool:
        return self._job is not None

    def report(self) -> dict:
        """Where the TV's captions stand, without acting on it."""
        return {"tv_wanted": self._job is not None, "tv_note": self._note}

    def expire(self, session: int) -> None:
        job = self._job
        if job is not None and job.session != session:
            self._end(NEW_CAST)

    def _end(self, note: str) -> None:
        self._job, self._note = None, note

    def request(self, w, engine, item: str | None, position: float | None) -> str:
        """Opt in; returns "" or why not. Nothing restarts until a later poll."""
        _cues, _covered, finished, running = engine.transcript()
        if item is None or position is None:
            return "Start a film on the TV or speaker first."
        if item != engine.item or not (running or finished):
            return "Start the transcript first."
        if not w.owner.offer_generated_subtitles(item, None):
            return UNSUPPORTED
        self._job, self._note = _Job(item, w.owner.cast_session), ""
        self._job.chosen = (w.owner.subtitle_view(item) or {}).get("selected")
        engine.read_whole_film()
        return ""

    def tick(self, w, engine, item: str | None, position: float | None, host: bool) -> dict:
        """Act if a restart is due, and say truthfully where the TV's captions stand."""
        if self._busy.acquire(blocking=False):
            try:
                self.expire(w.owner.cast_session)
                job = self._job
                if host and job is not None and job.item == item and position is not None:
                    self._step(w, engine, job, position)
            except Exception:  # noqa: BLE001 - captions must never break the status poll
                error_log.log("Showing generated captions failed", exc_info=True,
                              code="cast.backend_failure")
                self._end("The captions could not be prepared for the TV.")
            finally:
                self._busy.release()
        if self._job is None:
            engine.read_ahead_only()
        return self.report()

    def _step(self, w, engine, job: _Job, position: float) -> None:
        from cast_receiver_subtitles import GENERATED  # first use: it loads the whole streamer
        view = w.owner.subtitle_view(job.item)
        showing = view is not None and view["selected"] == GENERATED
        if (view is not None and not showing and job.given is not None
                and getattr(w.owner.bound_port(), "captions_failed", False)):
            return self._end(BURN_FAILED)
        if view is not None and not showing and (job.given is not None
                                                 or job.chosen not in (None, view["selected"])):
            return self._end(CHANGED if job.given is not None else RECHOSEN)
        cues, covered, finished, running = engine.transcript()
        complete = engine.read_to_end  # an earlier part still being read does not hold the TV back
        if job.given is not None and complete and covered <= job.given + 1 and showing:
            return self._end("The TV was given the complete generated captions." if finished else
                             "The TV was given the generated captions to the end of the film.")
        if not (running or finished):
            return self._end(STOPPED)
        far_enough = complete or covered - position >= LEAD
        if job.given is None:
            due = far_enough
            self._note = (f"Preparing captions for the TV: transcribed to {_clock(covered)}. The picture "
                          "restarts once, when they are far enough ahead or complete.")
        else:
            due = far_enough and position >= job.given - EDGE and covered > job.given + 1
            self._note = (f"Captions on the TV reach {_clock(job.given)}." if position < job.given
                          else "The TV's captions have run out; transcribing further before restarting.")
        if not due or w.owner.room.snapshot()["playback"]["status"] != "playing":
            return None  # a restart would unpause a paused film
        if not cues:
            return self._end(NOTHING) if finished else None
        if not self._on_our_stream(w, job):
            return None
        self._path = write(cues, job.item)
        if not w.owner.offer_generated_subtitles(job.item, self._path):
            return self._end(UNSUPPORTED)
        if not w.owner.handle("subtitles", {"index": GENERATED}, load_wait=0.0).get("accepted"):
            self._note = "The TV is busy, so the captions will be sent shortly."
            return None
        job.given = covered
        self._note = f"Restarting the picture with captions up to {_clock(covered)}."
        w._publish_portal_status()
        return None

    def _on_our_stream(self, w, job: _Job) -> bool:
        """A fresh TV read: cached status lags a remote's pause and another app's cast."""
        if time.monotonic() < job.read_after:
            return False
        read = getattr(w.owner.bound_port(), "live_state", None)
        live = read(job.item) if read is not None else None
        if self._job is not job or w.owner.cast_session != job.session:
            return False  # stopped or replaced while the TV was being read
        if live == "PLAYING" and w.owner.room.snapshot()["playback"]["status"] == "playing":
            return True
        if live == "":
            self._end(TAKEN)
        else:  # paused, or the TV could not be read
            job.read_after = time.monotonic() + REREAD
            self._note = WAITING
        return False
