"""The optional local speech engine: install on request, run one film at a time (#8530).

``faster-whisper`` is never a dependency of SmoothCast. It is installed, and its
model downloaded, only when the host presses the install control; audio stays on
this computer.
"""
from __future__ import annotations

import importlib.util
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

import error_log
import native_youtube
import paths
import subtitle_asr
import task_runtime

PACKAGE = "faster-whisper>=1.0,<2"
CHILD = str(pathlib.Path(__file__).with_name("subtitle_transcribe.py"))
MIN_FREE_BYTES = 700 * 1024 * 1024
LOW_FREE_BYTES = 300 * 1024 * 1024  # while running: playback needs what is left
LOW_MEMORY = "The transcript stopped because this computer is running low on memory."
HELD_AT = -1000.0  # further behind any part of a film than the child may read ahead
SHOW_AFTER_END = 1.5
LOG_TAIL = 2000
CUE_PAGE = 1000  # cues per transcript read; the page asks again for the rest
FAILURES = {"no_audio": "This film has no audio track to transcribe.",
            "extract": "The film's audio could not be read, so the transcript stopped."}


def _tail(data: bytes | str | None) -> str:
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return (data or "")[-LOG_TAIL:].strip()


def model_dir() -> pathlib.Path:
    return paths.data_dir() / "speech-model-tiny"


def sweep_captions() -> None:
    """Off-thread at startup: caption files a killed run left behind."""
    def work() -> None:
        import transcript_tv  # first use: not at daemon import (import budget)
        transcript_tv.sweep()
    SpeechEngine._spawn("speech-sweep", "sc-speech-sweep", work)


def _package_present() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def _can_install() -> bool:
    # Only ever into SmoothCast's own environment, never the system Python.
    return sys.prefix != sys.base_prefix and importlib.util.find_spec("pip") is not None


def _free_bytes() -> int:
    import psutil
    return int(psutil.virtual_memory().available)


def cue_page(cues: list, serial: int, token: int, since: int) -> dict:
    """The lines from ``since`` on for a page that holds that many of the text ``token``."""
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
    return {"token": serial, "from": first, "cues": rows, "total": len(cues)}


class SpeechEngine:
    """Thread-safe owner of the install and of the single transcription child."""

    def __init__(self, *, run=None, popen=subprocess.Popen, present=_package_present,
                 can_install=_can_install, folder=model_dir, free_bytes=_free_bytes, keep: bool = False) -> None:
        """``keep``: a finished text outlives this engine's next film (the queue's reader)."""
        self._keep, self._text = keep, None  # the text now being made, as players are offered it
        self._run, self._popen = run or self._run_tracked, popen
        self._installer = None  # the running install step, so that closing can kill it
        self._closed = False
        self._temp = ""  # the child's scratch directory: it holds the film's audio
        self._present, self._can_install = present, can_install
        self._folder, self._free = folder, free_bytes
        self._lock = threading.RLock()
        self._position_lock = threading.Lock()
        self._installing = False
        self._error = ""
        self._child = None
        self._item = ""
        self._cues: subtitle_asr.CueSession | None = None
        self._analysis: subtitle_asr.AnalysisProgress | None = None
        self._finished = False
        self._silent = False  # finished, and there was nothing to hear
        self._sound = 0  # the soundtrack this transcript reads
        self._others = 0  # soundtracks the film has besides it
        self._covered = 0.0  # film time the child has transcribed up to
        self._ended = False  # read to the end of the film; earlier parts may remain
        self._whole = False  # the TV needs more than the page's short look-ahead
        self._full = False  # the host wants the whole film transcribed
        self.held: object = None  # the cast the host pressed Stop for: opening a view must not restart it
        self._names: tuple[int, dict] = (0, {})  # (cast, speaker -> name the host gave); memory only
        self._position = 0.0  # last playback position a page reported
        self._began = 0.0  # film time this transcript starts at
        self._serial = 0  # names this transcript, so a page knows when to start its copy afresh
        self._fetching: object | None = None  # YouTube captions on their way (#9753)
        self._label = ""  # where loaded captions came from; "" for speech
        self._fetch_error = ("", "")  # (item, why its YouTube captions failed)
        import transcript_tv  # with the engine, not at daemon start (import budget)
        self.tv = transcript_tv.TvCaptions()

    def ready(self) -> bool:
        return (self._folder() / "ready").is_file() and self._present()

    def available(self) -> str:
        """Whether films can be read here, whatever is being read now."""
        return ("installing" if self._installing else "ready" if self.ready() else
                "missing" if self._present() or self._can_install() else "unavailable")

    def short_of_memory(self) -> bool:
        return self._free() < MIN_FREE_BYTES

    def upgradable(self) -> bool:
        """An older install without the better speech model or the voice model (#9950)."""
        folder = self._folder()
        return self.ready() and not ((folder / "base" / "ready").is_file()
                                     and (folder / "voxceleb_resnet34_LM.onnx").is_file())

    def install(self) -> bool:
        with self._lock:
            if self._closed or self._installing or (self.ready() and not self.upgradable()) or not (self._present() or self._can_install()):
                return False
            self._installing, self._error = True, ""
        self._spawn("speech-install", "sc-speech-install", self._install)
        return True

    @staticmethod
    def _spawn(name: str, thread_name: str, work) -> None:
        runtime = task_runtime.shared()
        runtime.spawn_daemon(name, runtime.scope(), lambda _scope: work(), thread_name=thread_name)

    def _run_tracked(self, command, *, check, capture_output, timeout):
        """``subprocess.run`` for the install steps, but ``close`` can reach the process."""
        with self._lock:
            if self._closed:
                raise OSError("SmoothCast is closing")
            process = self._installer = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out, err = process.communicate(timeout=timeout)
        finally:
            self._installer = None
            if process.returncode is None:  # timed out or interrupted
                process.kill()
                process.wait()
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, out, err)

    def close(self) -> None:
        """Daemon shutdown: end the transcript and any running install."""
        with self._lock:
            self._closed, process = True, self._installer
        if process is not None:
            process.kill()
        self.stop(discard=True)

    def _install(self) -> None:
        folder = self._folder()
        try:
            if not self._present():
                self._run([sys.executable, "-m", "pip", "install", "--only-binary=:all:", PACKAGE],
                          check=True, capture_output=True, timeout=900)
                importlib.invalidate_caches()
            folder.mkdir(parents=True, exist_ok=True)
            self._run([sys.executable, CHILD, "--download", str(folder)],
                      check=True, capture_output=True, timeout=900)
            self._run([sys.executable, CHILD, "--check", str(folder)],
                      check=True, capture_output=True, timeout=300)
            if not self._closed:
                (folder / "ready").write_text("tiny\n", encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 - offline, no wheel, full disk: all one honest state
            if self._closed:
                return  # killed by us, not a failure
            error_log.log(f"Speech engine install failed: {_tail(getattr(exc, 'stderr', None))}",
                          exc_info=True, code="cast.backend_failure")
            self._error = "Installation failed. Check the internet connection and free disk space, then try again."
        finally:
            self._installing = False

    def start(self, item: str, position: float, duration: float, ffmpeg: str, *,
              sound: int = 0, others: int = 0, label: str = "") -> str:
        """Transcribe soundtrack ``sound`` of ``item`` from ``position``; returns "" or why it cannot."""
        with self._lock:
            self.stop()
            if not self.ready():
                return "The speech engine is not installed."
            if not pathlib.Path(item).is_file():
                return "Only a film stored on this computer can be transcribed."
            if self.short_of_memory():
                return "Not enough free memory to run speech recognition now."
            subtitle_asr.validate(subtitle_asr.AsrRequest(enabled=True), ())
            errors = tempfile.TemporaryFile()  # a file, so a chatty child can never block
            # Ours to delete: a killed child cannot remove the film audio it extracted.
            temp = tempfile.mkdtemp(prefix="sc-asr-")
            try:
                child = self._popen([sys.executable, CHILD, "--run", str(self._folder()), item,
                                     f"{max(0.0, position):.3f}", ffmpeg, str(sound)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=errors, text=True,
                                    env={**os.environ, "TMPDIR": temp, "TEMP": temp, "TMP": temp})
            except OSError:
                errors.close()
                shutil.rmtree(temp, ignore_errors=True)
                raise
            self._temp = temp
            self._child, self._item, self._finished, self._error = child, item, False, ""
            self._covered, self._whole, self._full = max(0.0, position), False, False
            self._ended = self._silent = False
            self._sound, self._others = sound, others
            self._began = self._position = self._covered
            self._names = (0, {})  # a new transcript numbers its voices afresh
            self._serial = secrets.randbelow(2**31) + 1
            self._cues = subtitle_asr.CueSession(item, duration or None)
            self._analysis = subtitle_asr.AnalysisProgress(duration)
            import transcript_track  # first use: not at daemon import (import budget)
            self._text = transcript_track.add(transcript_track.Text(
                item, sound, self._cues, self._serial, others=others, label=label))
        cues = self._cues
        self._spawn("speech-cues", "sc-speech-cues", lambda: self._read(child, cues, errors, temp))
        return ""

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
                    if "cue" in row:
                        session.accept(session.source_id, session.generation, subtitle_asr.Cue(**row["cue"]))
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
            self._sound, self._others = text.sound, text.others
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

    def holds(self, item: str, sound: int) -> bool:
        """This soundtrack is being read, or has been read to the end: starting again would lose it."""
        with self._lock:
            return (self._item == item and self._sound == sound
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

    def page(self, token: int, since: int) -> dict:
        """One read of the full transcript: cues from ``since`` of the transcript ``token``.

        Another token means another transcript, so the read starts at its first cue."""
        with self._lock:
            session = self._cues  # arrival order, so that ``since`` stays right
            cues = [] if session is None else session.cues if session.log is None else session.log
            serial = self._serial if self._cues is not None else 0
            return {**cue_page(cues, serial, token, since), "begins": self._began, "covered": self._covered, "whole": self._full,
                    "earlier": self._ended and not self._finished and self._began > 0}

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
                  "upgrade": upgrade, "installing": self._installing, "analysis": analysis, "ending": ending}
        if native_youtube.video_id(item):
            with self._lock:
                fetching = self._fetching is not None
                failed, why = self._fetch_error
                result.update(youtube=True, upgrade=False, label=self._label, error=why if failed == item else "",
                              follow=fetching or follow,
                              state="fetching" if fetching else "finished" if cues is not None else "ready")
        return result
