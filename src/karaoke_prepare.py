"""Owner of the songs being prepared for singing: one at a time, in order, kept over a restart.

Nothing is downloaded or started unless the host asks. The work runs in ``karaoke_child``;
playback never waits for it. ``jobs.json`` holds what is still to do, so a restart goes on where
it was; a cancelled song is taken out of it and stays out.
"""
from __future__ import annotations

from collections.abc import Callable
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import error_log
import fingerprint
import heavy_model
import karaoke_check
import karaoke_ready
import model_files
import paths
import store
import subtitle_engine
import task_runtime

CHILD = str(Path(__file__).with_name("karaoke_child")) + ".py"  # the module's bare name: tests/unwired_modules.py follows it
DOWNLOAD_MB = 1460  # the models; the speech engine's own package adds a few hundred when absent
LICENCES = ("Spleeter (Deezer), Whisper (OpenAI) and RMVPE (RVC project), MIT licence; "
            "Omnilingual speech recognition (Meta), Apache licence 2.0")
MODELS = "2"  # written when all are there; an older set asks once more for the file it lacks
SPARE_MB = 500  # left free after the download, for playback and for the room's own files
MAX_JOBS = 100
# A song of 4 minutes took 1.0 GB at most with known words and 2.1 GB when they are written down by ear.
NEEDS_MB = {"known": 1400, "by ear": 2500}
SYSTEM_MB = 1000  # what a computer uses with nothing else open
LOW_FREE_BYTES = 400 * 1024 * 1024
WAIT_FOR_TURN = 5.0
WAIT_FOR_MEMORY = 60.0  # a program may be about to close; longer is a computer that is simply full
WHO = "karaoke"
QUIET = 600.0  # a child that says nothing for this long hangs
STEPS = {"identify": 0.0, "voice": 0.02, "melody": 0.08, "words": 0.13, "timing": 0.6}

NOT_YET = "What is needed to prepare songs is not installed yet."
NO_AUDIO = "This song's sound could not be read."
TOO_LONG = "This is longer than 20 minutes, too long to prepare as one song."
STOPPED = "Preparing this song stopped unexpectedly. Try again."
GONE = "The song's file is no longer where it was."
INSTALL_FAILED = "The download did not finish. Check the internet connection and try again: what already arrived is kept."
TOO_SMALL = ("This computer has {total} GB of memory in all. Preparing a song needs {need} GB of it free, "
             "more than it can spare.")
BY_EAR = " Songs with lyrics need less: put the words in a text file with the song's name beside it."
TOO_FULL = ("Preparing this song needs {need} GB of free memory and this computer has {free} GB free. "
            "Close other programs and try again.")
NO_ROOM = f"There is not enough free disk space: this needs {DOWNLOAD_MB + SPARE_MB} MB."


def model_dir() -> Path:
    return paths.data_dir() / "karaoke-models"


class Preparer:
    """Thread-safe; ``songs`` finds lyrics by recording (``portal_screen_lyrics.Songs``)."""

    def __init__(self, songs, *, folder: Callable[[], Path] = lambda: paths.data_dir() / "karaoke",
                 models: Callable[[], Path] = model_dir, popen=subprocess.Popen, run=None,
                 present=subtitle_engine._package_present, can_install=subtitle_engine._can_install,
                 free_bytes=subtitle_engine._free_bytes, total_bytes=lambda: _total_bytes(), ffmpeg: Callable[[], str] | None = None,
                 closing: threading.Event | None = None, ready: karaoke_ready.Ready | None = None,
                 changed: Callable[[], object] = lambda: None) -> None:
        self._songs, self._folder, self._models = songs, folder, models
        self._popen, self._run, self._free = popen, run or self._run_tracked, free_bytes
        self._total = total_bytes
        self._present, self._can_install = present, can_install
        self._ffmpeg = ffmpeg or _ffmpeg
        self.sung = ready or karaoke_ready.Ready(folder())
        self._changed = changed  # the room's rows say which songs are ready
        self._lock = threading.RLock()
        self._jobs: list[str] = list(self._store().read().get("songs", []))[:MAX_JOBS]
        self._last: dict[str, dict] = {}  # what became of a song in this run, for the page
        self._now: dict | None = None  # step, seconds and length of the running song
        self._child = None
        self._working = self._installing = False
        self._error = ""
        self._scope = task_runtime.shared().scope()
        self._closing = closing or threading.Event()  # set when the room closes
        if self._jobs and not self.ready():  # SmoothCast ended during the download they waited for
            self._give_up(NOT_YET)
        self._wake()

    def _free_disk(self) -> int:
        folder = self._models()
        while not folder.exists():
            folder = folder.parent
        return shutil.disk_usage(folder).free

    def _store(self) -> store.Store:
        return store.Store(self._folder() / "jobs.json")

    # -- what the host can ask ------------------------------------------------

    def ready(self) -> bool:
        try:
            return (self._models() / "ready").read_text(encoding="utf-8").strip() == MODELS and self._present()
        except (OSError, UnicodeError):
            return False

    def install(self) -> bool:
        with self._lock:
            if self._installing or self.ready() or self._too_small("known") or not (self._present() or self._can_install()):
                return False
            if self._free_disk() < (DOWNLOAD_MB + SPARE_MB) * 1024 * 1024:
                self._error = NO_ROOM
                return False
            self._installing, self._error = True, ""
        task_runtime.shared().spawn_daemon("karaoke-install", self._scope, lambda _scope: self._install(),
                                           thread_name="sc-karaoke-install")
        return True

    def start(self, media: list[str]) -> str:
        """Put these songs at the end of the work; returns "" or why that is not possible."""
        with self._lock:
            if not (self.ready() or self._installing):  # asked for together with the download: it waits
                return NOT_YET
            if small := self._too_small("known"):
                return small
            fresh = [song for song in dict.fromkeys(media) if song not in self._jobs]
            if len(self._jobs) + len(fresh) > MAX_JOBS:
                return f"At most {MAX_JOBS} songs can wait to be prepared."
            for song in fresh:
                self._last.pop(song, None)
            self._jobs += fresh
            if fresh and not self._save():
                self._jobs = [song for song in self._jobs if song not in fresh]
                return "The list of songs could not be written to the disk."
            self._wake()
        return ""

    def cancel(self, media: str | None) -> None:
        """Forget one song, or all of them; the running one is stopped at once."""
        with self._lock:
            running = self._jobs[0] if self._child is not None and self._jobs else None
            self._jobs = [song for song in self._jobs if media is not None and song != media]
            self._save()
            if running is not None and media in (None, running):
                self._child.kill()

    def view(self, media: str | None = None) -> dict:
        """The state for the page, and of one song when ``media`` names it. Never a path."""
        with self._lock:
            small = self._too_small("known")
            state = ("unavailable" if small else "installing" if self._installing else "ready" if self.ready() else
                     "missing" if self._present() or self._can_install() else "unavailable")
            result: dict = {"state": state, "error": small or self._error, "waiting": len(self._jobs),
                            "download_mb": DOWNLOAD_MB, "licences": LICENCES}
            song = self._songs_now([media] if media is not None else []).get(media)
            return result if song is None else {**result, "song": song}

    def overview(self) -> dict[str, dict]:
        """What goes on with every song somebody asked for, by path: for the host's queue."""
        with self._lock:
            return self._songs_now([*self._last, *self._jobs])

    def _songs_now(self, wanted: list) -> dict:
        found = {}
        for song in wanted:
            if song in self._jobs:
                ahead = self._jobs.index(song)
                found[song] = ({"state": "running", **self._now} if ahead == 0 and self._now is not None else
                               {"state": "waiting", "ahead": ahead})
            elif song in self._last:
                found[song] = dict(self._last[song])
        return found

    def _over(self) -> bool:
        return self._scope.cancelled or self._closing.is_set()

    # -- the work ---------------------------------------------------------------

    def _save(self) -> bool:
        if self._jobs:
            return self._store().write({"songs": self._jobs})
        try:  # no file means nothing to go on with, which a starting room can see at a glance
            self._store().path.unlink(missing_ok=True)
        except OSError:
            return self._store().write({"songs": []})
        return True

    def _give_up(self, problem: str) -> None:
        """Every song that waits is over, and says why."""
        self._last.update({song: _failed(problem) for song in self._jobs})
        self._jobs = []
        self._save()

    def _wake(self) -> None:
        with self._lock:
            if self._working or not self._jobs or not self.ready():
                return
            self._working = task_runtime.shared().spawn_daemon(
                "karaoke-prepare", self._scope, self._work, thread_name="sc-karaoke-prepare") is not None

    def _install(self) -> None:
        try:
            while not subtitle_engine.PACKAGES.acquire(timeout=0.5):  # the speech engine's own install
                if self._over():
                    return
            try:
                if not self._present():
                    self._run([sys.executable, "-m", "pip", "install", "--only-binary=:all:", subtitle_engine.PACKAGE],
                              check=True, capture_output=True, timeout=3600)
                    importlib.invalidate_caches()
            finally:
                subtitle_engine.PACKAGES.release()
            self._run([sys.executable, CHILD, "--download", str(self._models())],
                      check=True, capture_output=True, timeout=4 * 3600)  # a slow line is no failure
            (self._models() / "ready").write_text(MODELS + "\n", encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 - offline, no wheel, full disk: all one honest state
            if self._over():
                return  # ended by us, not a failure
            detail = subtitle_engine._tail(getattr(exc, "stderr", None))
            error_log.log(f"Karaoke preparation install failed: {detail}", exc_info=True, code="cast.backend_failure")
            with self._lock:
                self._error = NO_ROOM if model_files.DISK_FULL in detail else INSTALL_FAILED
                self._give_up(self._error)
        finally:
            self._installing = False
        if self.ready():
            self._wake()

    def _run_tracked(self, command, *, check: bool, capture_output: bool, timeout: float) -> None:
        """``subprocess.run`` for a step of the install, but one that ends when the room closes.

        Its input stays open while SmoothCast lives, so the child also sees an owner that was killed.
        Only the last step's errors matter, and a file takes them: a chatty child can never block."""
        with tempfile.TemporaryFile() as errors:
            child = self._popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors)
            try:
                until = time.monotonic() + timeout
                while child.poll() is None:
                    if self._closing.wait(0.5) or self._over():
                        raise OSError("The install was ended")
                    if time.monotonic() > until:
                        raise subprocess.TimeoutExpired(command, timeout)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
                child.stdin.close()
            if child.returncode:
                errors.seek(max(0, errors.seek(0, 2) - subtitle_engine.LOG_TAIL))
                raise subprocess.CalledProcessError(child.returncode, command, b"", errors.read())

    def _work(self, scope: task_runtime.Scope) -> None:
        while True:
            with self._lock:
                if self._over() or not self._jobs:
                    if not self._jobs:
                        self._tidy()
                    self._working = False
                    return
                media = self._jobs[0]
                self._now = {"step": "identify", "part": 0.0}
            outcome: dict | None = _failed(STOPPED)
            try:
                outcome = self._one(media, scope)
            except Exception:  # noqa: BLE001 - one odd song must not end the work on the others
                error_log.log("Preparing a song failed", exc_info=True, code="cast.backend_failure")
            with self._lock:
                self._now, self._child = None, None
                if self._over():
                    self._working = False
                    return  # still in the list: the next start goes on with it
                if media in self._jobs:
                    self._jobs.remove(media)
                    self._save()
                    if outcome is not None:
                        self._last[media] = outcome

    def _tidy(self) -> None:
        """With no song left to go on with, what an interrupted one had finished is of no use.
        A whole result that could not be put away yet is: the next try takes it."""
        for left in (self._folder() / "work").glob("*"):
            if not (left / "result.json").is_file():
                shutil.rmtree(left, ignore_errors=True)

    def _too_small(self, words: str) -> str:
        """Why this computer can never do it, or ""."""
        total, need = self._total(), NEEDS_MB[words]
        return "" if total >= (need + SYSTEM_MB) << 20 else TOO_SMALL.format(total=_gb(total), need=_gb(need << 20))

    def _wait_for_turn(self, media: str, scope: task_runtime.Scope, words: str) -> dict | None:
        """Until no other long model job runs and there is memory: {}. None when the song was taken
        out, or what to say when the memory does not come."""
        need, until = NEEDS_MB[words] << 20, None
        while (busy := not heavy_model.take(WHO)) or self._free() < need:
            if busy:
                until = None
            else:
                heavy_model.release(WHO)
                until = until or time.monotonic() + WAIT_FOR_MEMORY
                if time.monotonic() >= until:
                    return _failed(TOO_FULL.format(need=_gb(need), free=_gb(self._free())) + (BY_EAR if words == "by ear" else ""))
            with self._lock:
                if media not in self._jobs:
                    return None
                self._now = {"step": "turn" if busy else "memory", "part": 0.0}
            if scope.wait(WAIT_FOR_TURN) or self._over():
                return None
        return {}

    def _one(self, media: str, scope: task_runtime.Scope) -> dict | None:
        if not Path(media).is_file():
            return _failed(GONE)
        recording = fingerprint.exact_hash(media, scope=scope)
        work = self._folder() / "work" / recording.split(":", 1)[1]
        given, words = self._songs.given(media, recording)
        rows = [line["text"] for line in given["lines"]] if given else words.splitlines()
        order = {"source": media, "ffmpeg": self._ffmpeg(), "models": str(self._models()), "work": str(work),
                 "rows": karaoke_check.singable(rows), "length": _length(media)}
        result = store.Store(work / "result.json", None).read()
        if not result:
            needs = "known" if order["rows"] else "by ear"
            if small := self._too_small(needs):
                return _failed(small + BY_EAR)
            if (waited := self._wait_for_turn(media, scope, needs)) != {}:
                return waited
            try:
                problem = self._follow(media, order)
            finally:
                heavy_model.release(WHO)
            if self._over():
                return None
            with self._lock:
                if media not in self._jobs:  # cancelled
                    shutil.rmtree(work, ignore_errors=True)
                    return None
            result = store.Store(work / "result.json", None).read()
            if problem or not result:
                shutil.rmtree(work, ignore_errors=True)
                return _failed(problem or STOPPED)
        document, said = karaoke_check.settle(recording, result["placed"], given, bool(order["rows"]))
        self._songs.profiles.keep_music(recording, work / "music.m4a")
        kept = self._songs.profiles.save(
            recording, prepared=said,
            melody=karaoke_check.judge_by(result["melody"], (document or given or {}).get("lines", [])),
            **({"document": document} if document is not None else {}))
        shutil.rmtree(work, ignore_errors=True)
        if not kept:
            return _failed("The result could not be written to the disk.")
        if said["outcome"] in karaoke_check.USABLE:
            self.sung.add(media)
            self._changed()
        return {"state": "done", "result": said}

    def _follow(self, media: str, order: dict) -> str:
        """Run the child to its end; returns "" or what went wrong, in plain words."""
        problem = ""
        Path(order["work"]).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile() as errors:  # a file, so a chatty child can never block
            with self._lock:
                if media not in self._jobs or self._over():
                    return ""
                child = self._child = self._popen(
                    [sys.executable, CHILD, "--run"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=errors, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            heard = [time.monotonic()]
            watch = task_runtime.shared().scope()
            task_runtime.shared().spawn_daemon("karaoke-watch", watch, lambda s: self._watch(s, child, heard),
                                               thread_name="sc-karaoke-watch")
            try:
                child.stdin.write(json.dumps(order) + "\n")
                child.stdin.flush()  # kept open: the child ends when it closes
                for line in child.stdout:
                    heard[0] = time.monotonic()
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        continue  # a library's stray print
                    if not isinstance(row, dict):
                        continue  # another one, a number by itself
                    if row.get("failed") == "too_long":
                        problem = TOO_LONG
                    elif row.get("step") in STEPS:
                        self._now = _progress(row, bool(order["rows"]))
                    if self._free() < LOW_FREE_BYTES:
                        problem = "This stopped because the computer is running low on memory. Try again later."
                        child.kill()
            except OSError:
                problem = STOPPED
            finally:
                watch.cancel()
                child.kill()
                status = child.wait()
                child.stdin.close()
            if status and not problem and media in self._jobs and not self._over():
                errors.seek(max(0, errors.seek(0, 2) - subtitle_engine.LOG_TAIL))
                detail = subtitle_engine._tail(errors.read())
                error_log.log(f"Karaoke preparation exited {status}: {detail}", code="cast.backend_failure")
                problem = NO_AUDIO if "ffmpeg could not read" in detail else STOPPED
        return problem

    def _watch(self, scope: task_runtime.Scope, child, heard: list[float]) -> None:
        """End a child that hangs, and the running one when the room closes."""
        while not scope.wait(1.0):
            if self._over() or time.monotonic() - heard[0] > QUIET:
                child.kill()
                return


def _progress(row: dict, known: bool) -> dict:
    """The step and how much of the whole work is behind it; steps differ in how long they take."""
    names = [name for name in STEPS if not (known and name == "words")]
    first = STEPS[row["step"]] if not (known and row["step"] == "timing") else STEPS["words"]
    after = names[names.index(row["step"]) + 1:]
    last = STEPS[after[0]] if after else 1.0
    if known and after and after[0] == "timing":
        last = STEPS["words"]
    done = min(1.0, row["seconds"] / row["length"]) if row.get("length") else 0.0
    return {"step": row["step"], "part": round(first + (last - first) * done, 3)}


def _failed(problem: str) -> dict:
    return {"state": "failed", "problem": problem}


def _gb(size: int) -> str:
    return f"{size / 2**30:.1f}".removesuffix(".0")


def _total_bytes() -> int:
    import psutil
    return int(psutil.virtual_memory().total)


def _ffmpeg() -> str:
    import media_tools
    return str(media_tools.resolve_media_tool("ffmpeg"))


def _length(media: str) -> float | None:
    import karaoke_audio
    from media_probe_runner import _run_ffprobe_json
    try:
        return float(_run_ffprobe_json(media, cancel=None, formats=karaoke_audio.FORMATS)["format"]["duration"])
    except Exception:  # noqa: BLE001 - unknown length only means no percentage at first
        return None


