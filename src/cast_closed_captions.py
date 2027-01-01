"""Closed captions hidden in the picture of a film that is cast, as files the encoder can draw into it.

Whether there are any is looked up once the film has played for a while, slowly: the start of a film, from
a disk or share that is only just fast enough, needs all of it. Taking them out reads the whole film, so
that waits until somebody asks for them.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import tempfile

import closed_captions
import error_log
import subtitle_pictures
import task_runtime


_SETTLED, _EVERY = 15.0, 1.0           # seconds of film played before the look; how often that is checked


class HiddenCaptions:
    def __init__(self, film: Path, codec: str, length: float, position: Callable[[], float | None]) -> None:
        self.film, self._codec, self._length, self._position = film, codec, length, position
        self.services: list[int] = []       # what it has; only closed_captions.UNREAD when nothing here can read them
        self.looking = closed_captions.possible(codec)      # nobody knows yet whether it has any
        self.wanted = 0                     # the one being taken out for somebody
        self.failed = self._taken = False
        self._folder = tempfile.TemporaryDirectory(prefix="sc-captions-", ignore_cleanup_errors=True)
        self._programs = subtitle_pictures.Programs()
        self._scope = task_runtime.shared().scope()
        task_runtime.shared().spawn_daemon("cast-captions-look", self._scope, lambda _scope: self._look())

    def file(self, service: int) -> Path | None:
        path = Path(self._folder.name) / f"{service}.ass"
        return path if self._taken and path.is_file() else None

    def take_out(self, service: int, done: Callable[[], None]) -> None:
        """Call *done* when the file is there, unless something else was asked for meanwhile."""
        going, self.wanted, self.failed = bool(self.wanted), service, False
        self._done = done
        if not going:
            task_runtime.shared().spawn_daemon("cast-captions", self._scope, lambda _scope: self._take_out())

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
            closed_captions.write(self._programs.run, self.film, self._codec, Path(self._folder.name))
            self._taken = True
        except (subtitle_pictures.CannotDraw, OSError, ValueError):
            if not self._scope.cancelled:
                error_log.log("Closed captions could not be taken out of a film", exc_info=True, code="subtitle.unreadable")
        service, self.wanted = self.wanted, 0
        if service and not self._scope.cancelled:
            self.failed = self.file(service) is None
            if not self.failed:
                self._done()
