"""Transcripts the host chose to keep on this computer (#8530). Off unless the host switches it on.

One private file for each soundtrack of a film, in the data folder. Its name is made with a random key kept
beside it, so nobody can tell from a known path or title that a film was here. A text goes when the host
deletes it, when the setting is switched off, when its film's file has changed, with a guest's upload, and
the oldest go when there are too many. Nothing here ever leaves the computer.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import threading
import time

import error_log
import paths
import store
import subtitle_asr
import task_runtime
import transcript_track

MOST, ROOM = 200, 50 * 1024 * 1024  # texts, and bytes of them together
EVERY = 15.0  # seconds between two copies of a text that is still growing
KEY = "key"


def folder() -> Path:
    return paths.data_dir() / "transcripts"


def _files() -> list[Path]:
    try:
        return sorted(folder().glob("*.json"))
    except OSError:
        return []


def _delete(files: Iterable[Path]) -> int:
    """How many could not be deleted; the others are."""
    stuck = 0
    for path in list(files):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            stuck += 1
    if stuck:
        error_log.log(f"{stuck} kept transcript files could not be deleted", code="cast.backend_failure")
    return stuck


def count() -> int:
    return len(_files())


class Kept:
    """Thread-safe. ``on`` is the host's setting, ``uploads`` the folder of files people sent."""

    def __init__(self, on: Callable[[], bool] = lambda: False, uploads: Callable[[], Path | None] = lambda: None) -> None:
        self.on, self._uploads = on, uploads
        self._lock = threading.RLock()  # held for every write and delete, so a deleted text is not written again
        self._looked: set[str] = set()  # films whose kept texts are in memory by now
        self._written: dict[tuple[int, str], tuple[tuple, float]] = {}  # text -> what was written of it, and when
        self._working = False
        self.failed = False  # the last text could not be written
        self.stuck = 0  # files that could not be deleted
        self._held = True  # there may be something to delete once the setting is off

    # -- looked at for every status of the room, so cheap ---------------------------

    def look(self, films: Iterable[str]) -> None:
        """Fetch the texts of films new to the room; write those that have changed. However the setting
        went off, what was kept goes now."""
        if not self.on():
            if self._held:
                self._held, self._looked = False, set()
                self._spawn(self._purge_if_off)
            return
        self._held = True
        films = set(films)
        with self._lock:
            self._looked &= films
            if self._working or not (films - self._looked or self._changed()):
                return
            self._working = True
        if not self._spawn(lambda: self._catch_up(films)):
            self._working = False

    @staticmethod
    def _spawn(work: Callable[[], None]) -> bool:
        runtime = task_runtime.shared()
        return runtime.spawn_daemon("transcript-kept", runtime.scope(), lambda _scope: work(),
                                    thread_name="sc-transcript-kept") is not None

    def _purge_if_off(self) -> None:
        with self._lock:
            if not self.on():
                self.purge()

    def _changed(self) -> list[transcript_track.Text]:
        now = time.monotonic()
        return [text for text in transcript_track.texts() if (text.finished or text.queued and text.reached)
                and (old := self._written.get((text.serial, text.film), ((), 0.0)))[0] != self._state(text)
                and (text.finished and not self.failed or now - old[1] >= EVERY)]

    @staticmethod
    def _state(text: transcript_track.Text) -> tuple:
        return text.finished, text.reached if not text.finished else 0, text.revision

    def _catch_up(self, films: set[str]) -> None:
        try:
            for film in sorted(films - self._looked):
                for text in self.load(film):
                    if text.finished and transcript_track.find(film, text.sound) is None:
                        self._written[text.serial, text.film] = self._state(text), time.monotonic()
                        transcript_track.add(text)
                self._looked.add(film)
            while self._write_changed():
                pass
        except BaseException:  # noqa: BLE001 - whatever it was, the next look may try again; raised on unchanged
            self._working = False
            raise

    def _write_changed(self) -> bool:
        """False when nothing was left to write, decided under the lock: what changes later is the next look's."""
        with self._lock:
            changed = self._changed() if self.on() else []
            self._working = bool(changed)
        for text in changed:
            if not self.save(text) and self.failed:
                self._working = False
                return False  # tried again in a while, not at once
        return bool(changed)

    # -- files ----------------------------------------------------------------------

    def _name(self, film: str) -> str:
        path = folder() / KEY
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            self.purge()  # texts without the key they were named with could never be found again
            key = secrets.token_bytes(32)
            folder().mkdir(parents=True, exist_ok=True, mode=0o700)
            store.replace_bytes(path, key)
        return hmac.new(key, film.encode("utf-8", "surrogateescape"), hashlib.sha256).hexdigest()[:32]

    def save(self, text: transcript_track.Text) -> bool:
        """False, and said so on the page, when it could not be written. Reading goes on either way."""
        state = self._state(text)  # before the lines: one that arrives meanwhile is written next time
        root = self._uploads()
        row = {"seen": text.seen, "sound": text.sound, "others": text.others, "label": text.label, "asked": text.asked,
               "language": text.language, "heard": text.heard, "finished": text.finished, "silent": text.silent, "reached": text.reached,
               "joined": text.joined, "model": text.model, "upload": root is not None and root in Path(text.film).parents, "cues": [asdict(cue) for cue in list(text.session.cues)]}
        with self._lock:
            if not self.on() or not transcript_track.has(text):
                return False
            self._written[text.serial, text.film] = state, time.monotonic()
            try:
                path = folder() / f"{self._name(text.film)}-{text.sound}.json"
                store.replace_bytes(path, json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))
                self._make_room(path)
            except OSError:
                if not self.failed:
                    error_log.log("A transcript could not be kept", exc_info=True, code="cast.backend_failure")
                self.failed = True
                self._written[text.serial, text.film] = (), time.monotonic()
                return False
            self.failed = False
            return True

    @staticmethod
    def _make_room(newest: Path) -> None:
        """The oldest go first, never the one just written."""
        rows = sorted(((path.stat().st_mtime_ns, path.stat().st_size, path) for path in _files() if path != newest), reverse=True)
        left, number = ROOM - newest.stat().st_size, 1
        for _when, size, path in rows:
            left, number = left - size, number + 1
            if left < 0 or number > MOST:
                _delete([path])

    def load(self, film: str) -> list[transcript_track.Text]:
        """The kept texts of this unchanged film; files that no longer fit it go."""
        with self._lock:
            if not self.on() or not self._usable():
                return []
            found, now = [], transcript_track.seen(film)
            for path in folder().glob(self._name(film) + "-*.json"):
                try:
                    row = json.loads(path.read_bytes())
                    if now is None or tuple(row["seen"]) != now:
                        raise ValueError("the film has changed")
                    found.append(self._text(film, row))
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    _delete([path])
            return found

    def _usable(self) -> bool:
        """Whether there are texts that can be found. Without their key they can not, and they go."""
        if (folder() / KEY).exists():
            return True
        if _files():
            self.purge()
        return False

    @staticmethod
    def _text(film: str, row: dict) -> transcript_track.Text:
        session = subtitle_asr.CueSession(film)
        for cue in row["cues"]:
            cue["word_timing"] = tuple(cue["word_timing"]) if cue["word_timing"] else None
            session.cues.append(subtitle_asr.Cue(**cue))
        text = transcript_track.Text(film, int(row["sound"]), session, secrets.randbelow(2**31) + 1, others=int(row["others"]),
                                     label=str(row["label"]), asked=str(row["asked"]))
        text.finished, text.silent, text.queued = row["finished"] is True, row["silent"] is True, True
        text.heard, text.reached, text.joined = float(row["heard"]), float(row["reached"]), float(row["joined"])
        text.model = str(row.get("model", ""))
        text.read_as = text.asked or str(row["language"])
        return text

    def part(self, film: str, sound: int, asked: str) -> transcript_track.Text | None:
        """What had been read of this soundtrack when SmoothCast ended, to go on from there."""
        return next((text for text in self.load(film) if text.sound == sound and text.asked == asked), None)

    def forget(self, film: str, sound: int | None = None, *, unfinished: bool = False) -> bool:
        """Delete the kept texts of a film; ``unfinished``: only one that was not read to its end. False when one
        is still there."""
        with self._lock:
            if not self._usable():
                return True
            if unfinished and not any(text.sound == sound and not text.finished for text in self.load(film)):
                return True
            return not _delete(folder().glob(f"{self._name(film)}-{'*' if sound is None else sound}.json"))

    def left(self, films: Iterable[str]) -> None:
        """These films have left the room. A text of a file somebody sent goes with it."""
        root = self._uploads()
        for film in films:
            if root is not None and root in Path(film).parents:
                self.forget(film)

    def purge(self) -> None:
        """Delete everything: texts, half-written ones and the key. The key goes first: what cannot be deleted
        now can then not be read either, and the next start deletes it."""
        with self._lock:
            self._written.clear()
            self.failed, self.stuck = False, 0
            try:
                paths_ = sorted(folder().iterdir(), key=lambda path: path.name != KEY)
            except OSError:
                return  # there is none
            self.stuck = _delete(paths_)
            if not self.stuck:
                folder().rmdir()

    def tidy(self, films: Iterable[str]) -> None:
        """At a start: what a killed run left half written, and texts of sent files that have gone meanwhile."""
        with self._lock:
            if not self.on():
                self.purge()
                return
            if not self._usable():
                return
            here = {self._name(film) for film in films}
            for path in list(folder().iterdir()):
                if path.name == KEY:
                    continue
                try:
                    gone = path.suffix != ".json" or path.name[:32] not in here and json.loads(path.read_bytes())["upload"]
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    gone = True
                if gone:
                    _delete([path])
