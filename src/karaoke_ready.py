"""Which songs are ready for singing, and of which the host still has to be told (#10196).

Kept beside the prepared songs, so the one message is neither lost by a reload nor shown twice by a
second page. The queue's rows are made from it: no file is read or identified for them.
"""
from __future__ import annotations

from pathlib import Path
import threading

import store

MAX_SONGS = 500


def file(folder: Path) -> Path:
    return folder / "ready.json"


class Ready:
    def __init__(self, folder: Path) -> None:
        self._store, self._lock = store.Store(file(folder)), threading.Lock()
        kept = self._store.read().get("songs")
        self._told = {song: told is True for song, told in kept.items()} if isinstance(kept, dict) else {}

    def __contains__(self, media: object) -> bool:
        return media in self._told

    def add(self, media: str) -> None:
        with self._lock:
            self._told.pop(media, None)  # the newest last, for the limit
            self._told[media] = False
            while len(self._told) > MAX_SONGS:
                del self._told[next(iter(self._told))]
            self._store.write({"songs": self._told})

    def waiting(self) -> int:
        """Songs the host was not told about yet."""
        with self._lock:
            return sum(not told for told in self._told.values())

    def tell(self) -> list[str]:
        """Those songs, once: whoever asks next gets an empty list."""
        with self._lock:
            fresh = [song for song, told in self._told.items() if not told]
            if fresh:
                self._told.update(dict.fromkeys(fresh, True))
                self._store.write({"songs": self._told})
            return fresh
