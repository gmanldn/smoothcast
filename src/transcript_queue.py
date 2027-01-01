"""Transcripts for films waiting in the room: one after another, whether or not anything is cast (#8530).

The host asks for them; everyone in the room can read them. A cast that is starting, a cast's own live
transcript and a conversion for the TV go first: the reader stands still until they are done and then goes on where
it was; so do the copies made for Play Locally. Beside a film converted for the /screen page it reads on at the lowest priority, which took nothing from
that film when it was measured: no pause, no later first picture. A rule to wait until the conversion is
twenty seconds ahead was measured too and brought nothing, so there is none. It shares the turn for long model jobs with the preparation of songs.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
import threading
import time
from typing import Any, NamedTuple

import error_log
import heavy_model
import native_youtube
from portal_errors import PortalRequestError
import queue_metadata
import server_films
import subtitle_engine
import task_runtime
import transcript_kept
import transcript_sound
import transcript_track
import transcript_waiting

WHO = "speech"
MAX_JOBS = 50
LOOK = 1.0  # seconds between two looks at whether it may work
QUIET_LOOKS = 5  # looks without any other work before it goes on
CONVERTING = 0.2  # of one processor core: less than this is not a conversion under way

CASTING, LIVE = "A cast is starting first.", "The transcript of what is playing goes first."
CONVERSION = "Converting a film goes first."
BUSY = "This computer is busy converting a film. The lines come afterwards."
STARVED = 60.0  # seconds without getting any further, before a page is told why
TURN = "A song is being prepared for singing first."
MEMORY = "It goes on when this computer has more free memory."
NO_FILE = "This film is not a file on the SmoothCast computer, so it cannot be transcribed."
NOT_READ = "This film's soundtracks could not be read."
STOPPED = "Speech recognition stopped before the end of the film. Start it again."
NOT_DELETED = "This transcript could not be deleted from the disk. Try again, or delete all kept transcripts in Settings."
YOUTUBE_WAITS = "A YouTube video brings its own captions. Play it to read them here."
SERVER_FILM = "A transcript needs the film's file on this computer. The media server's own subtitles are in the player."
FULL = f"At most {MAX_JOBS} films can wait for a transcript."


class Job(NamedTuple):
    film: str
    sound: int
    others: int
    label: str
    duration: float
    asked: str = ""
    again: bool = False  # although the same recording may have a text elsewhere in the queue


class Conversions:
    """Whether an encoder of SmoothCast's own is at work for a cast or a stored copy. One for a browser does not count."""

    def __init__(self) -> None:
        self._spent: dict[int, float] = {}

    def __call__(self) -> bool:
        import portal_media  # first use: not at daemon import (import budget)
        import psutil
        spent = {}
        try:
            for child in psutil.Process().children():
                try:
                    if child.pid not in portal_media.converting and child.name().lower().startswith("ffmpeg"):
                        spent[child.pid] = sum(child.cpu_times()[:2])
                except psutil.Error:
                    continue  # it has just ended
        except psutil.Error:
            return False
        before, self._spent = self._spent, spent
        return any(now - before[pid] >= CONVERTING * LOOK for pid, now in spent.items() if pid in before)


class Reader:
    """Thread-safe. ``first`` says what else has to go first now, or ""."""

    def __init__(self, first: Callable[[], str], ffmpeg: Callable[[], str], *, engine=None, installer=None,
                 probe: Callable[[Path], Any] | None = None, converting: Callable[[], bool] | None = None,
                 kept: transcript_kept.Kept | None = None, waiting: Path | None = None,
                 unasked: Callable[[], bool] = lambda: False) -> None:
        """``unasked``: whether films are read without a press. ``waiting``: where the films still to be read are noted, if the queue is saved. ``installer`` is the engine that owns the install; both read the same folder."""
        self._first, self._ffmpeg = first, ffmpeg
        self._engine = engine or subtitle_engine.SpeechEngine(keep=True)
        self._installer = installer or self._engine  # whose install the page shows
        self._probe, self._converting = probe or _probe, converting or Conversions()
        self._lock = threading.RLock()
        self.kept, self._waiting = kept or transcript_kept.Kept(), waiting
        self._here: set[str] = set()  # the films in the room
        self._unasked, self._offered = unasked, set[str]()  # films begun without a press: once, so a cancelled one stays so
        self._jobs: list[Job] = []
        self._failed: dict[str, str] = {}
        self._known: dict[str, tuple[tuple | None, Any]] = {}
        self._why = ""  # what the first film waits for
        self._working = False
        self._scope = task_runtime.shared().scope()

    # -- what a page can ask ----------------------------------------------------

    def start(self, film: str, sound: int | None = None, asked: str | None = None, again: bool = False) -> str:
        """Read this film after those already asked for; returns "" or why that is not possible. ``again``: also
        when there is a finished text, which goes."""
        if not Path(film).is_file():
            return NO_FILE
        media = self._media(film)
        if media is None:
            return NOT_READ
        rows = transcript_sound.rows(media)
        if not rows:
            return subtitle_engine.FAILURES["no_audio"]
        sound = transcript_sound.heard(media) if sound is None else sound
        label = next((row["label"] for row in rows if row["index"] == sound), None)
        if label is None:
            return transcript_sound.UNKNOWN
        if not self._engine.ready():
            return "The speech engine is not installed."
        job = Job(film, sound, len(rows) - 1, label, float(getattr(media, "duration", 0) or 0), asked or "", again)
        with self._lock:
            text = transcript_track.find(film, sound)
            if text is not None and text.finished and (again or asked is not None and text.asked != asked):
                if lacking := self._engine.short_of_memory():
                    return lacking  # the text stays until another can be begun
                transcript_track.drop(text)  # read again, perhaps as another language
                self.kept.forget(film, sound)
                text = None
            if job in self._jobs or (text is not None and text.finished):
                return ""
            if asked is not None:
                self._jobs = [old for old in self._jobs if old.film != film]
            if len(self._jobs) >= MAX_JOBS:
                return FULL
            self._failed.pop(film, None)
            self._jobs.append(job)
            self._note()
            if not self._working:
                self._working = task_runtime.shared().spawn_daemon(
                    "transcript-queue", self._scope, self._work, thread_name="sc-transcript-queue") is not None
        return ""

    def cancel(self, film: str) -> None:
        """Take a film out; one being read ends within a second and its unfinished text goes."""
        with self._lock:
            self._jobs = [job for job in self._jobs if job.film != film]
            self._failed.pop(film, None)
            self._note()

    def _note(self) -> None:
        """Write down what is still to be read; called with every change of it, under the lock."""
        transcript_waiting.write(self._waiting, self._jobs)

    def restore(self, films: Iterable[str]) -> None:
        """After a start: clean up, then go on with the films that were being read and are still here."""
        films = list(films)
        self.kept.tidy(films)
        if self._waiting is not None:
            for film, sound, asked in transcript_waiting.read(self._waiting, films):
                self.start(film, sound, asked or None)
            with self._lock:
                self._note()

    def forget(self, film: str) -> None:
        """Delete a film's transcript everywhere, one under way included."""
        self._drop(film)
        if not self.kept.forget(film):
            raise PortalRequestError(500, NOT_DELETED)

    def _drop(self, film: str) -> None:
        self.cancel(film)
        for text in transcript_track.texts():
            if text.film == film:
                transcript_track.drop(text)

    def forget_all(self) -> None:
        for film in {*(job.film for job in list(self._jobs)), *(text.film for text in transcript_track.texts())}:
            self._drop(film)
        self.kept.purge()

    def keep(self, films: Iterable[str]) -> None:
        """Only these films are still in the room: work and texts of any other end."""
        films = list(films)
        wanted = set(films)
        with self._lock:
            if any(job.film not in wanted for job in self._jobs):
                self._jobs = [job for job in self._jobs if job.film in wanted]
                self._note()
            left, self._here = self._here - wanted, wanted
            for gone in [film for film in self._failed if film not in wanted]:
                del self._failed[gone]
            for gone in [film for film in self._known if film not in wanted]:
                del self._known[gone]
        transcript_track.keep_only(wanted)
        if left and self.kept.on():
            task_runtime.shared().spawn_daemon("transcript-left", self._scope, lambda _scope: self.kept.left(left),
                                               thread_name="sc-transcript-left")
        self.kept.look(wanted)
        self._begin(films)

    def _begin(self, films: list[str]) -> None:
        """Read films new to the room without a press, in the order of the queue, if the host wants that."""
        with self._lock:
            self._offered &= set(films)
            new = [film for film in dict.fromkeys(films) if film not in self._offered] if self._unasked() else []
            if not new or not self._engine.ready():
                return
            self._offered.update(new)

        def begin(_scope: task_runtime.Scope) -> None:
            for film in new:  # a file is looked into, so not on the room's thread
                if native_youtube.video_id(film) is None and self.start(film) == FULL:
                    self._offered.discard(film)  # when there is room again
        task_runtime.shared().spawn_daemon("transcript-unasked", self._scope, begin, thread_name="sc-transcript-unasked")

    def view(self, film: str, token: int = 0, since: int = 0, fixes: int = 0, *, sounds: bool = False) -> dict:
        """How far this film is and its lines from ``since`` on, in the words of the cast's transcript."""
        media = self._media(film) if sounds and Path(film).is_file() else None
        with self._lock:
            ahead = next((n for n, job in enumerate(self._jobs) if job.film == film), None)
            job, why, error = self._jobs[ahead] if ahead is not None else None, self._why, self._failed.get(film, "")
        text = transcript_track.find(film, job.sound if job else None)
        live = text is not None and not text.finished and job is None  # the cast's own transcript is reading it
        state = ("waiting" if ahead else "running" if ahead == 0 or live else "finished" if text
                 else self._installer.available())
        analysis = self._engine.view(film, None, discard=False)["analysis"] if ahead == 0 else None
        cues = list(text.session.cues) if text else []
        ending = transcript_sound.ending(text.silent, text.others) if text and text.finished and not cues else ""
        return {"state": state, "place": ahead, "why": why if ahead == 0 else "", "slow": ahead == 0 and why == BUSY, "error": error or (self._installer.install_error if state == "missing" else ""), "ending": ending,
                "line": "", "live": live, "follow": live or ahead is not None, "analysis": analysis, "whole": True, "queued": True,
                "upgrade": not self._installer.install_view() and self._installer.upgradable(),
                "installing": bool(self._installer.install_view()), "install": self._installer.install_view(),
                **subtitle_engine.cue_page(text.session if text else None, text.serial if text else 0, token, since, fixes),
                "asked": text.asked if text else job.asked if job else "", "language": text.language if text else "", "model": text.model if text else "", "better": self._engine.larger(), "doubt": text is not None and text.doubt,
                "joined": text.joined if text else 0.0, "keeps": self.kept.on(), "unkept": self.kept.failed,
                "begins": 0.0, "covered": cues[-1].end if cues else 0.0, "earlier": False,
                "position": None, "names": {}, "stopped": False, "sounds": transcript_sound.rows(media),
                "sound": text.sound if text else job.sound if job else transcript_sound.heard(media),
                "source_duration": float(getattr(media, "duration", 0) or 0) or None, "cast_session": None}

    def close(self) -> None:
        self._scope.cancel()
        self._engine.close()

    # -- the work -----------------------------------------------------------------

    def _media(self, film: str) -> Any:
        """What the film holds, looked at once for each state of its file; None when it cannot be read."""
        now = transcript_track.seen(film)
        with self._lock:
            known = self._known.get(film)
        if known is None or known[0] != now:
            try:
                known = now, self._probe(Path(film))
            except Exception:  # noqa: BLE001 - a damaged file has many ways to fail; all one honest answer
                error_log.log("A film's soundtracks could not be read", exc_info=True, code="cast.backend_failure")
                known = now, None
            with self._lock:
                self._known[film] = known
        return known[1]

    def _work(self, scope: task_runtime.Scope) -> None:
        while True:
            with self._lock:
                if scope.cancelled or not self._jobs:
                    self._working, self._why = False, ""
                    return
                job, self._why = self._jobs[0], ""
            try:
                problem = self._one(job, scope)
            except task_runtime.Cancelled:
                continue
            except Exception:  # noqa: BLE001 - one odd film must not end the work on the others
                error_log.log("Transcribing a queued film failed", exc_info=True, code="cast.backend_failure")
                problem = STOPPED
            finally:
                self._engine.stop()  # a finished text stays with its film
                heavy_model.release(WHO)
            if not scope.cancelled:  # else this film is gone on with after the next start
                text = transcript_track.find(job.film, job.sound)
                if text is None or not text.finished:
                    self.kept.forget(job.film, job.sound, unfinished=True)
                self.kept.look(self._here)
            with self._lock:
                if job in self._jobs:
                    self._jobs.remove(job)
                    if not scope.cancelled:
                        self._note()
                    if problem:
                        self._failed[job.film] = problem

    def _wanted(self, job: Job, scope: task_runtime.Scope) -> bool:
        with self._lock:
            return not scope.cancelled and job in self._jobs

    def _busy(self) -> str:
        """Why it must stand still now, or "" and then the turn for long model jobs is its own."""
        why = self._first() or (CONVERSION if self._converting() else "")
        if why:
            heavy_model.release(WHO)
            return why
        return "" if heavy_model.take(WHO) else TURN

    def _starved(self, since: float) -> bool:
        import portal_media  # first use: not at daemon import (import budget)
        return bool(portal_media.converting) and time.monotonic() - since > STARVED

    def _one(self, job: Job, scope: task_runtime.Scope) -> str:
        """Read one film to its end; returns "" or what went wrong, in plain words."""
        if not job.again and transcript_track.same_recording(job.film, job.sound, scope, job.asked) is not None:
            return ""
        part = self.kept.part(job.film, job.sound, job.asked)
        if part is not None and part.finished:
            transcript_track.add(part)
            return ""
        quiet = QUIET_LOOKS  # nothing was heard to be at work before the first look
        started = standing = False
        reached, since = None, time.monotonic()
        while self._wanted(job, scope):
            why = self._busy()
            quiet = 0 if why else quiet + 1
            if not started and not why and quiet >= QUIET_LOOKS:
                if lacking := self._engine.short_of_memory():
                    why = f"{lacking} {MEMORY}" if self._engine.larger() else MEMORY
                    heavy_model.release(WHO)
                else:
                    problem = self._engine.start(job.film, part.reached if part else 0.0, job.duration, self._ffmpeg(), sound=job.sound,
                                                 others=job.others, label=job.label, asked=job.asked, earlier=part)
                    if problem:
                        return problem
                    self._engine.keep_whole()
                    started = True
            elif started:
                view = self._engine.view(job.film, None, discard=False)
                if view["state"] != "running":
                    return "" if view["state"] == "finished" and not view["error"] else view["error"] or STOPPED
                if why or (standing and quiet < QUIET_LOOKS):
                    self._engine.hold()
                    standing = True
                elif standing:
                    self._engine.resume()
                    standing = False
            if reached != (now := self._engine.transcript()[1]) or standing:
                reached, since = now, time.monotonic()
            waits = why or (self._why if standing or not started else "")
            with self._lock:
                self._why = waits or (BUSY if self._starved(since) else "")
            self.kept.look(self._here)
            scope.wait(LOOK)
        return ""


def asked(w, payload: dict) -> dict:
    """A film of the queue, by its opaque id; ``portal_transcript`` has checked who asks.

    Looking into the file is left to the request's own thread."""
    op, host = payload.get("op"), payload.get("_portal_host") is True
    if op not in ("cues", "start_full", "stop", "correct", "forget"):
        raise PortalRequestError(400, "Unknown transcript action.")
    film = next((path for path in w.queue if queue_metadata.portal_queue_id(path) == payload["film"]), None)
    if film is None:
        raise PortalRequestError(404, "That queue item is no longer here")
    if native_youtube.video_id(film) is not None:
        raise PortalRequestError(409, YOUTUBE_WAITS)
    if server_films.parts(film) is not None:
        raise PortalRequestError(409, SERVER_FILM)
    reader = w.transcripts
    import transcript_words  # with the first transcript, not at daemon start (import budget)
    asked = transcript_words.language(payload)

    def answer() -> dict:
        if op == "correct":
            token, line, words = transcript_words.corrected(payload)
            text = transcript_track.find(film)
            if text is None or text.serial != token or not transcript_track.correct(text.session, line, words):
                raise PortalRequestError(409, transcript_words.GONE)
            reader.kept.look(w.held_items())
        if op == "stop":
            reader.cancel(film)
        elif op == "forget":
            reader.forget(film)
        elif op == "start_full" and (reason := reader.start(film, payload.get("sound"), asked, again=payload.get("again") is True)):
            raise PortalRequestError(409, reason)
        display = w.owner.playback_display(film)  # None unless this very film is on the TV
        return {**reader.view(film, payload.get("token", 0), payload.get("since", 0), payload.get("fixes", 0), sounds=host),
                "position": display[0] if display else None, "can_control": host}
    return {"_answer": answer}


def _probe(film: Path) -> Any:
    import streamer  # first use: it is loaded with the first cast
    return streamer.ffprobe(film)
