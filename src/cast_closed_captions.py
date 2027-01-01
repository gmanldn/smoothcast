"""Closed captions hidden in the picture of a film that is cast, as files the encoder can draw into it.

Whether there are any is looked up once the film has played for a while, slowly: the start of a film, from
a disk or share that is only just fast enough, needs all of it. Taking them out reads the whole film, so
that waits until somebody asks for them, and takes half of what the disk or
share can give, unless that would take too long.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import tempfile
import threading
import time

import closed_captions
import error_log
import subtitle_pictures
import task_runtime


_SETTLED, _EVERY = 15.0, 1.0           # seconds of film played before the look; how often that is checked

_SAMPLE, _SAMPLE_SECONDS = 32 * 1024 * 1024, 3.0
_LONGEST = 900.0                        # seconds before a read that nobody could time is given up
_PATIENCE = 300.0                       # seconds somebody waits so that the film keeps half of the disk; not longer
_FASTEST = 100e6                        # bytes a second: more is not to be had while the film is being taken apart


def _speed(film: Path) -> float:
    """Bytes a second this film can be read at now, tried in its middle, which nothing has read yet."""
    with open(film, "rb", buffering=0) as file:
        file.seek(film.stat().st_size // 2)
        began, got = time.monotonic(), 0
        while got < _SAMPLE and time.monotonic() - began < _SAMPLE_SECONDS:
            part = file.read(1024 * 1024)
            if not part:
                break
            got += len(part)
        return min(_FASTEST, got / max(1e-6, time.monotonic() - began))


class HiddenCaptions:
    def __init__(self, film: Path, codec: str, length: float, position: Callable[[], float | None]) -> None:
        self.film, self._codec, self._length, self._position = film, codec, length, position
        self.services: list[int] = []       # what it has; only closed_captions.UNREAD when nothing here can read them
        self.looking = closed_captions.possible(codec)      # nobody knows yet whether it has any
        self.wanted = 0                     # the one being taken out for somebody
        self.failed = self._taken = False
        self.wait = 0.0                     # seconds that taking them out needs in all; 0 when nobody can say
        self._folder = tempfile.TemporaryDirectory(prefix="sc-captions-", ignore_cleanup_errors=True)
        self._programs = subtitle_pictures.Programs()
        self._change, self._going = threading.Lock(), False     # one read of the film at a time, whatever is asked for
        self._scope = task_runtime.shared().scope()
        task_runtime.shared().spawn_daemon("cast-captions-look", self._scope, lambda _scope: self._look())

    def file(self, service: int) -> Path | None:
        path = Path(self._folder.name) / f"{service}.ass"
        return path if self._taken and path.is_file() else None

    def take_out(self, service: int, done: Callable[[], None]) -> None:
        """Call *done* when the file is there, unless something else was asked for meanwhile."""
        with self._change:
            self.wanted, self.failed, self._done = service, False, done
            if not self._going:
                self._going = task_runtime.shared().spawn_daemon(
                    "cast-captions", self._scope, lambda _scope: self._take_out()) is not None

    def close(self) -> None:
        self.wanted = 0
        self._scope.cancel()
        self._programs.close()
        self._folder.cleanup()

    def _look(self) -> None:
        began: float | None = None
        while began is None or (self._position() or 0.0) < began + _SETTLED:
            began = self._position() if began is None else min(began, self._position() or began)
            if self._scope.wait(_EVERY):
                return
        try:
            with tempfile.TemporaryDirectory(prefix="sc-captions-") as folder:
                self.services = closed_captions.found(self._programs.run, self.film, self._codec, self._length, Path(folder), gently=True)
        except (subtitle_pictures.CannotDraw, OSError, ValueError):
            pass                            # a film that cannot be read this way has none to offer
        self.looking = False

    def _take_out(self) -> None:
        try:
            speed, pace = _speed(self.film), 0.0
            if speed > 0:
                self.wait = self.film.stat().st_size / speed
                if self._length > 0 and 2 * self.wait <= _PATIENCE:
                    self.wait *= 2
                    pace = self._length / self.wait
            closed_captions.write(self._programs.run, self.film, self._codec, Path(self._folder.name), pace=pace,
                                  limit=max(_LONGEST, 2 * self.wait))
            self._taken = True
        except (subtitle_pictures.CannotDraw, OSError, ValueError):
            if not self._scope.cancelled:
                error_log.log("Closed captions could not be taken out of a film", exc_info=True, code="subtitle.unreadable")
        with self._change:
            service, self.wanted, self._going = self.wanted, 0, False
        if service and not self._scope.cancelled:
            self.failed = self.file(service) is None
            if not self.failed:
                self._done()
