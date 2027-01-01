"""The optional local speech engine: one film at a time (#8530). ``speech_install`` puts it here.

``faster-whisper`` is never a dependency of SmoothCast. It is installed, and its
model downloaded, only when the host presses the install control; audio stays on
this computer.
"""
from __future__ import annotations

import json
import os
import pathlib
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable

import error_log
import native_youtube
import speech_install
import subtitle_asr
from speech_install import (CHILD, LOG_TAIL, PACKAGE, PACKAGES,  # noqa: F401 - other features install the same package
                            _can_install, _package_present, _tail, model_dir)

MIN_FREE_BYTES = 700 * 1024 * 1024
LOW_FREE_BYTES = 300 * 1024 * 1024  # while running: playback needs what is left
LOW_MEMORY = "The transcript stopped because this computer is running low on memory."
HELD_AT = -1000.0  # further behind any part of a film than the child may read ahead
SHOW_AFTER_END = 1.5
CUE_PAGE = 1000  # cues per transcript read; the page asks again for the rest
FAILURES = {"no_audio": "This film has no audio track to transcribe.",
            "extract": "The film's audio could not be read, so the transcript stopped."}


def sweep_captions() -> None:
    """Off-thread at startup: caption files a killed run left behind."""
    def work() -> None:
        import transcript_tv  # first use: not at daemon import (import budget)
        import subtitle_open
        transcript_tv.sweep()
        subtitle_open.sweep()
    SpeechEngine._spawn("speech-sweep", "sc-speech-sweep", work)


def _free_bytes() -> int:
    import psutil
    return int(psutil.virtual_memory().available)


LOW, LOWEST = "10", "19"  # as ``nice`` counts; playback and its encoder come first


def _priority(nobody_waits: bool) -> dict:
    """Windows gives a program its place when it is started; elsewhere the child takes it itself."""
    if not sys.platform.startswith("win"):
        return {}
    return {"creationflags": 0x40 if nobody_waits else 0x4000}  # idle, below normal


def cue_page(session, serial: int, token: int, since: int, fixes: int = 0) -> dict:
    """The lines from ``since`` on for a page that holds that many of the text ``token``, and the
    corrections after the first ``fixes``. Lines are counted in arrival order, so both stay right."""
    cues = [] if session is None else session.cues if session.log is None else session.log
    fixed = [] if session is None else session.fixes
    first = min(since, len(cues)) if token == serial else 0
    rows = []
    for cue in cues[first:first + CUE_PAGE]:
        row = {"start": round(cue.start, 3), "end": round(cue.end, 3), "text": cue.text}
        speaker = getattr(cue, "speaker", None)  # optional, from speaker identification
        if type(speaker) is int and speaker >= 0:
            row["speaker"] = speaker
        measured = getattr(cue, "speech_seconds", None)
        if measured is not None:
            row["speech_seconds"] = measured
        words = getattr(cue, "word_timing", None)
        if words:
            row["word_timing"] = [dict(word) for word in words]
        rows.append(row)
    return {"token": serial, "from": first, "cues": rows, "total": len(cues), "fixes": len(fixed),
            "fixed": [list(fix) for fix in fixed[fixes:]] if token == serial else []}


class SpeechEngine(speech_install.Installer):
    """Thread-safe owner of the single transcription child, and of the install."""

    def __init__(self, *, run=None, popen=subprocess.Popen, present=_package_present,
                 can_install=_can_install, folder=model_dir, free_bytes=_free_bytes, keep: bool = False,
                 wanted: Callable[[], str] = str) -> None:
        """``keep``: a finished text outlives this engine's next film (the queue's reader). ``wanted``: the larger
        model the host chose, or ""."""
        super().__init__(run=run, present=present, can_install=can_install, folder=folder)
        self._wanted = wanted
        self._keep, self._text = keep, None  # the text now being made, as players are offered it
        self._popen, self._free = popen, free_bytes
        self._temp = ""  # the child's scratch directory: it holds the film's audio
        self._position_lock = threading.Lock()
        self._child = None
        self._item = ""
        self._cues: subtitle_asr.CueSession | None = None
        self._analysis: subtitle_asr.AnalysisProgress | None = None
        self._finished = False
        self._silent = False  # finished, and there was nothing to hear
        self._sound = 0  # the soundtrack this transcript reads
        self._others = 0  # soundtracks the film has besides it
        self._asked = ""  # the language somebody chose for it
        self._covered = 0.0  # film time the child has transcribed up to
        self._ended = False  # read to the end of the film; earlier parts may remain
        self._whole = False  # the TV needs more than the page's short look-ahead
        self._full = False  # the host wants the whole film transcribed
        self.held: object = None  # the cast the host pressed Stop for: opening a view must not restart it
        self._auto = 0  # the ``_serial`` of a transcript that started by itself (#10178)
        self._names: tuple[int, dict] = (0, {})  # (cast, speaker -> name the host gave); memory only
        self._voices = 0  # numbers taken before a restart
        self._position = 0.0  # last playback position a page reported
        self._began = 0.0  # film time this transcript starts at
        self._serial = 0  # names this transcript, so a page knows when to start its copy afresh
        self._fetching: object | None = None  # YouTube captions on their way (#9753)
        self._label = ""  # where loaded captions came from; "" for speech
        self._fetch_error = ("", "")  # (item, why its YouTube captions failed)
        import transcript_tv  # with the engine, not at daemon start (import budget)
        self.tv = transcript_tv.TvCaptions()

    def larger(self) -> str:
        """The larger model films are read with: the chosen one, once it is here."""
        name = self._wanted()
        return name if name and self.has_larger(name) else ""

    def short_of_memory(self) -> str:
        """Why no film can be begun now, or ""."""
        free, name = self._free(), self.larger()
        if name:
            import speech_models  # loaded with the page
            larger = speech_models.LARGER[name]
            if free < (need := larger.needs):
                return (f"The {larger.title} speech model needs {need / 1e9:.1f} GB of free memory and this computer has "
                        f"{free / 1e9:.1f} GB. Close other programs, or choose the standard model in Settings.")
        return "Not enough free memory to run speech recognition now." if free < MIN_FREE_BYTES else ""

    def close(self) -> None:
        """Daemon shutdown: end the transcript and any running install."""
        with self._lock:
            self._closed, process = True, self._installer
        if process is not None:
            process.kill()
        self.stop(discard=True)

    def start(self, item: str, position: float, duration: float, ffmpeg: str, *,
              sound: int = 0, others: int = 0, label: str = "", asked: str = "", earlier=None) -> str:
        """Transcribe soundtrack ``sound`` of ``item`` from ``position``; returns "" or why it cannot.

        ``earlier``: the text of all before ``position``, read before a restart.
        ``asked``: the language somebody says is spoken, else it is recognised."""
        with self._lock:
            self.stop()
            if not self.ready():
                return "The speech engine is not installed."
            if not pathlib.Path(item).is_file():
                return "Only a film stored on this computer can be transcribed."
            if lacking := self.short_of_memory():
                return lacking
            larger = self.larger()
            subtitle_asr.validate(subtitle_asr.AsrRequest(enabled=True), ())
            errors = tempfile.TemporaryFile()  # a file, so a chatty child can never block
            # Ours to delete: a killed child cannot remove the film audio it extracted.
            temp = tempfile.mkdtemp(prefix="sc-asr-")
            try:
                child = self._popen([sys.executable, CHILD, f"--run={larger}" if larger else "--run", str(self._folder()), item,
                                     f"{max(0.0, position):.3f}", ffmpeg, str(sound), *([LOWEST if self._keep else LOW, (earlier.read_as if earlier else asked).partition("-")[0]] if self._keep or asked else []), *(["chosen" if earlier.asked else "joined"] if earlier else [])],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=errors, text=True, **_priority(self._keep),
                                    env={**os.environ, "TMPDIR": temp, "TEMP": temp, "TMP": temp})
            except OSError:
                errors.close()
                shutil.rmtree(temp, ignore_errors=True)
                raise
            self._temp = temp
            self._child, self._item, self._finished, self._error = child, item, False, ""
            self._covered, self._whole, self._full = max(0.0, position), False, False
            self._ended = self._silent = False
            self._sound, self._others, self._asked = sound, others, asked
            self._began = self._position = self._covered
            self._names, self._voices = (0, {}), 0  # a new transcript numbers its voices afresh
            self._serial = secrets.randbelow(2**31) + 1
            self._cues = subtitle_asr.CueSession(item, duration or None)
            self._analysis = subtitle_asr.AnalysisProgress(duration)
            import transcript_track  # first use: not at daemon import (import budget)
            self._text = transcript_track.add(transcript_track.Text(
                item, sound, self._cues, self._serial, others=others, label=label, asked=asked))
            self._text.queued = self._keep
            if earlier is not None:
                self._voices = self._text.go_on(earlier, position)
                self._analysis.intervals = [(0.0, position)]
        cues = self._cues
        self._spawn("speech-cues", "sc-speech-cues", lambda: self._read(child, cues, errors, temp))
        return ""

    def start_auto(self, cast: tuple, item: str, position: float, duration: float, ffmpeg: str) -> None:
        """``start`` without a press: never over a transcript or a Stop of this cast."""
        with self._lock:  # one step, so that a Stop or Start pressed meanwhile wins
            if self._closed or self._item or self.held == cast:
                return
            self._error = self.start(item, position, duration, ffmpeg)  # the page says why not
            if not self._error:
                self._auto = self._serial

    def stop_auto(self) -> None:
        """The setting went off: end a running transcript that started by itself."""
        with self._lock:
            if self._child is not None and self._auto == self._serial:
                self.stop()

    def _read(self, child, session: subtitle_asr.CueSession, errors, temp: str = "") -> None:
        try:
            self._follow(child, session, errors)
        finally:  # however the child ended, an OOM kill included
            if temp:
                shutil.rmtree(temp, ignore_errors=True)

    def _follow(self, child, session: subtitle_asr.CueSession, errors) -> None:
        for line in child.stdout:
            try:
                row = json.loads(line)
                with self._lock:
                    if child is not self._child:
                        break
                    if "model" in row and self._text is not None:
                        self._text.model = str(row["model"])
                    if "cue" in row:
                        if row["cue"].get("language") == "zh" and self._text is not None:
                            self._text.one_script(row["cue"])
                        if row["cue"].get("speaker") is not None:
                            row["cue"]["speaker"] += self._voices
                        session.accept(session.source_id, session.generation, subtitle_asr.Cue(**row["cue"]))
                    if self._text is not None:
                        self._text.heard += float(row.get("heard", 0))
                    if row.get("finished"):
                        self._finished, self._began = True, 0.0  # nothing is left unread
                        self._silent = bool(row.get("silent"))
                        if self._text is not None:
                            self._text.finished, self._text.silent = True, self._silent
                    self._ended = self._ended or bool(row.get("ended"))
                    if "analysis" in row and self._analysis is not None:
                        self._analysis.record(row["analysis"], time.monotonic())
                    if "done" in row:
                        self._covered = max(self._covered, float(row["done"]))
                        if self._text is not None:
                            self._text.reached = self._covered
                        if self._full:  # the child exits without positions, and the page may be shut
                            self._send(child, self._position)
                        if self._free() < LOW_FREE_BYTES:
                            self._child, self._error = None, LOW_MEMORY
                            child.kill()
                    if "failed" in row:
                        self._error = FAILURES.get(row["failed"], FAILURES["extract"])
                        if row["failed"] != "no_audio":  # a silent film is not our fault
                            error_log.log(f"Speech audio extraction failed: {_tail(row.get('detail'))}",
                                          code="cast.backend_failure")
            except (ValueError, TypeError, AttributeError, RecursionError):
                continue  # a library's stray print is not a cue
        status = child.wait()
        with self._lock:
            failed = bool(status) and child is self._child
            if child is self._child:
                self._child = None
                if failed:
                    self._error = "Speech recognition stopped unexpectedly."
        with errors:
            if failed:  # a kill we asked for is not a failure
                errors.seek(max(0, errors.seek(0, 2) - LOG_TAIL))
                error_log.log(f"Speech recognition exited {status}: {_tail(errors.read())}",
                              code="cast.backend_failure")

    def stop(self, *, discard: bool = False) -> None:
        with self._lock:
            child, self._child, self._cues, self._item = self._child, None, None, ""
            temp, self._temp = self._temp, ""
            text, self._text = self._text, None
            if text is not None and not (text.finished and self._keep):
                import transcript_track  # loaded when the text was made
                transcript_track.drop(text)
            self._fetching, self._label, self._fetch_error = None, "", ("", "")
            self._full = self._ended = False
            self._analysis = None
            self.tv.reset(discard=discard)
        if child is not None:
            child.kill()
        if temp:  # now, not only in the reader thread, which a closing daemon may not run
            shutil.rmtree(temp, ignore_errors=True)

    def begin_captions(self, item: str) -> object | None:
        """Expect finished captions for ``item``; None while they are already on their way."""
        with self._lock:
            if self._closed or (self._fetching is not None and self._item == item):
                return None
            self.stop()
            self._item, self._finished, self._error = item, False, ""
            self._fetching = object()
            return self._fetching

    def captions_current(self, token: object) -> bool:
        return self._fetching is token

    def finish_captions(self, token: object, cues: list, label: str, error: str) -> None:
        """Keep fetched captions in memory only; a stop or another item drops a late result."""
        with self._lock:
            if self._fetching is not token:
                return
            self._fetching = None
            if error:
                self._fetch_error, self._item = (self._item, error), ""
                return
            session = subtitle_asr.CueSession(self._item)
            session.cues = list(cues)
            self._cues, self._finished, self._label = session, True, label
            self._began, self._covered = 0.0, cues[-1].end if cues else 0.0
            self._names = (0, {})
            self._serial = secrets.randbelow(2**31) + 1

    def load(self, text) -> None:
        """Show a text that was already read, without reading anything again."""
        with self._lock:
            self.stop()
            self._item, self._finished, self._error = text.film, True, ""
            self._cues, self._serial, self._silent = text.session, text.serial, text.silent
            self._sound, self._others, self._asked = text.sound, text.others, text.asked
            self._began, self._covered = 0.0, text.session.cues[-1].end if text.session.cues else 0.0
            self._names = (0, {})

    def hold(self) -> None:
        """Stand still after the part under way, for as long as this is called again within half a minute."""
        with self._lock:
            self._position, child = HELD_AT, self._child
            waits, self._whole = not self._whole, False
        if child is not None:
            if not waits:
                self._tell(child, "limit")
            self._send(child, HELD_AT)

    def resume(self) -> None:
        """Go on after ``hold``."""
        with self._lock:
            self._position = 0.0
        self.read_whole_film()

    def holds(self, item: str, sound: int, asked: str | None = None) -> bool:
        """This soundtrack is being read, or has been read to the end: starting again would lose it."""
        with self._lock:
            return (self._item == item and self._sound == sound and asked in (None, self._asked)
                    and (self._child is not None or (self._cues is not None and self._finished)))

    @property
    def reading(self) -> bool:
        return self._child is not None

    @property
    def sound(self) -> int:
        return self._sound

    @property
    def item(self) -> str:
        return self._item

    def transcript(self) -> tuple[list[subtitle_asr.Cue], float, bool, bool]:
        """Cues so far, the film time they reach, and whether it is complete or still running."""
        with self._lock:
            cues = list(self._cues.cues) if self._cues is not None else []
            return cues, self._covered, self._finished, self._child is not None

    @property
    def read_to_end(self) -> bool:
        """Nothing is left to read ahead of where the transcript started."""
        return self._finished or self._ended

    def page(self, token: int, since: int, fixes: int = 0) -> dict:
        """One read of the full transcript: cues from ``since`` of the transcript ``token``.

        Another token means another transcript, so the read starts at its first cue."""
        import transcript_track  # first use: not at daemon import (import budget)
        with self._lock:
            serial = self._serial if self._cues is not None else 0
            return {**cue_page(self._cues, serial, token, since, fixes), "asked": self._asked,
                    "model": self._text.model if self._text is not None else "", "better": self.larger(),
                    "doubt": self._text is not None and self._text.doubt,
                    "language": transcript_track.spoken(self._cues) if self._cues is not None and not self._label else "", "begins": self._began, "covered": self._covered, "whole": self._full,
                    "earlier": self._ended and not self._finished and self._began > 0}

    def correct(self, token: int, line: int, words: str) -> bool:
        import transcript_track  # first use: not at daemon import (import budget)
        with self._lock:
            return self._cues is not None and token == self._serial and transcript_track.correct(self._cues, line, words)

    def names(self, cast: int) -> dict:
        """The host's speaker names for this cast; another cast forgets them."""
        with self._lock:
            if self._names[0] != cast:
                self._names = (cast, {})
            return dict(self._names[1])

    def rename(self, cast: int, speaker: int, name: str) -> None:
        """Name one speaker for this cast; an empty name goes back to the number."""
        with self._lock:
            names = self.names(cast)
            names.pop(str(speaker), None)
            if name:
                names[str(speaker)] = name
            self._names = (cast, names)

    def keep_whole(self) -> bool:
        """Keep a running transcript and request full coverage; False if none."""
        with self._lock:
            if not self._full and self._child is not None and self._analysis is not None:
                self._analysis.begin_full_stage()
            self._full = self._child is not None
            full = self._full
        if full:
            self.read_whole_film()
        return full

    def _send(self, child, position: float) -> None:
        # Owner polls, guest polls and the reader may overlap; one position line at a time is enough.
        if not self._position_lock.acquire(blocking=False):
            return
        try:
            child.stdin.write(f"pos {position:.1f}\n")
            child.stdin.flush()
        except (OSError, ValueError):
            pass  # the child has just exited; the reader records why
        finally:
            self._position_lock.release()

    def read_whole_film(self) -> None:
        """Lift the child's look-ahead limit, so a restart of the TV is worth making."""
        with self._lock:
            child = None if self._whole else self._child
            self._whole = self._whole or child is not None
        if child is not None:
            self._tell(child, "all")

    @staticmethod
    def _tell(child, word: str) -> None:
        try:
            child.stdin.write(word + "\n")
            child.stdin.flush()
        except (OSError, ValueError):
            pass  # the child has just exited; the reader records why

    def read_ahead_only(self) -> None:
        """Put the look-ahead limit back: the TV no longer wants the whole film."""
        with self._lock:
            if self._full:
                return
            child, self._whole = (self._child if self._whole else None), False
        if child is not None:
            self._tell(child, "limit")

    def view(self, item: str | None, position: float | None, showing: bool = True, *,
             discard: bool = True) -> dict:
        """State for the page; also tells the child how far playback has got.

        ``discard=False`` is a reader off the owner thread: it never ends a transcript."""
        with self._lock:
            if discard and self._item and self._item != item:
                self.stop(discard=True)  # another film, or playback ended
            elif not discard and (self._item or None) != item:
                position = None  # changed under the reader: no line for the wrong film
            child, cues = self._child, self._cues
            line, last = "", 0.0
            if cues is not None and cues.cues:
                last = cues.cues[-1].end + SHOW_AFTER_END
            if cues is not None and position is not None and showing:
                line = next((c.text for c in reversed(cues.cues)
                             if c.start <= position < c.end + SHOW_AFTER_END), "")
            upgrade = not self._installing and self.upgradable()
            state = ("running" if child is not None else
                     "installing" if self._installing else
                     "finished" if cues is not None and self._finished else self.available())
            count = len(cues.cues) if cues is not None else 0
            error = self._error
            ending = ""
            if state == "finished" and not count and not self._label:
                import transcript_sound  # first use: not at daemon import (import budget)
                ending = transcript_sound.ending(self._silent, self._others)
            analysis = (self._analysis.snapshot(now=time.monotonic(), running=child is not None, full=self._full)
                        if self._analysis is not None and self._item == item else None)
            # The page keeps asking while there is still text ahead of playback.
            follow = child is not None or bool(last and (position is None or position < last))
        if child is not None and position is not None:
            self._position = position
            self._send(child, position)
        result = {"state": state, "line": line, "cues": count, "error": error, "follow": follow,
                  "upgrade": upgrade, "installing": self._installing, "install": self.install_view(), "analysis": analysis, "ending": ending}
        if native_youtube.video_id(item):
            with self._lock:
                fetching = self._fetching is not None
                failed, why = self._fetch_error
                result.update(youtube=True, upgrade=False, label=self._label, error=why if failed == item else "",
                              follow=fetching or follow,
                              state="fetching" if fetching else "finished" if cues is not None else "ready")
        return result
