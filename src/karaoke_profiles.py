"""What is kept for one exact recording: its timed lyrics, its melody and its music.

Keyed by the SHA-256 of the whole file, never by title or path: another mix, an edit or a new
rip is another recording.
"""
from __future__ import annotations

from pathlib import Path

import fingerprint
import karaoke_document
import paths
import store

MAX_BYTES = 8 * 1024 * 1024
MAX_MUSIC = 300  # songs, about 4 MB each


class Profiles:
    """Worker-side store; ``folder`` is asked for on first use, so constructing it touches nothing."""

    def __init__(self, folder=lambda: paths.data_dir() / "karaoke") -> None:
        self._folder = folder

    def _path(self, recording: str) -> Path:
        if not fingerprint.valid_exact_key(recording):
            raise ValueError("a profile needs an exact recording key")
        return self._folder() / f"{recording.split(':', 1)[1]}.json"

    def load(self, recording: str) -> dict:
        """What was kept for this recording; {} for nothing or a damaged file."""
        path = self._path(recording)
        try:
            if path.stat().st_size > MAX_BYTES:
                return {}
        except OSError:
            return {}
        kept = store.Store(path).read()
        document = kept.get("document")
        try:
            whole = document is None or karaoke_document.sound(document, recording)
        except (KeyError, TypeError, ValueError, AttributeError):
            whole = False
        return kept if whole else {}

    def save(self, recording: str, **fields: object) -> bool:
        """Set these fields and keep the others; False when the disk refused."""
        return store.Store(self._path(recording)).update(lambda kept: kept.update(fields))

    def music(self, recording: str) -> Path | None:
        """The song without its voice, when it was made and is still kept."""
        path = self._path(recording).with_suffix(".m4a")
        return path if path.is_file() else None

    def keep_music(self, recording: str, made: Path) -> None:
        """Move it here; the oldest go when there are more than a household's worth."""
        if not made.is_file():
            return
        self._folder().mkdir(parents=True, exist_ok=True)
        made.replace(self._path(recording).with_suffix(".m4a"))
        songs = sorted(self._folder().glob("*.m4a"), key=lambda path: path.stat().st_mtime)
        for old in songs[:-MAX_MUSIC]:
            old.unlink(missing_ok=True)
