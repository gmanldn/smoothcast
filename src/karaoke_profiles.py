"""What is kept for one exact recording: its timed lyrics and the correction a person made.

Keyed by the SHA-256 of the whole file, never by title or path: another mix, an edit or a new
rip is another recording. A person's correction lives in its own file, keyed by the exact lines
it was made for, so making the lyrics again never overwrites or inherits it.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import fingerprint
import karaoke_document
import lyrics_sync
import paths
import store

MAX_BYTES = 8 * 1024 * 1024
MAX_MUSIC = 300  # songs, about 4 MB each
FIRST_AUDIO = 0  # the browser plays the file's first audio track, so that is the one timed


def revision(document: dict) -> str:
    """The exact words and times, whatever file or model they came from."""
    said = json.dumps([[line["t"], line["text"], [[w["t"], w["text"]] for w in line["words"]]]
                       for line in document["lines"]], ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(said.encode("utf-8", "surrogatepass")).hexdigest()


class Profiles:
    """Worker-side store; ``folder`` is asked for on first use, so constructing it touches nothing."""

    def __init__(self, folder=lambda: paths.data_dir() / "karaoke") -> None:
        self._folder = folder

    def _path(self, recording: str) -> Path:
        if not fingerprint.valid_exact_key(recording):
            raise ValueError("a profile needs an exact recording key")
        return self._folder() / f"{recording.split(':', 1)[1]}.json"

    def _corrections(self) -> lyrics_sync.ManualTimingOffsets:
        return lyrics_sync.ManualTimingOffsets(self._folder() / "timing-corrections.json")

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
        made.replace(self._path(recording).with_suffix(".m4a"))
        songs = sorted(self._folder().glob("*.m4a"), key=lambda path: path.stat().st_mtime)
        for old in songs[:-MAX_MUSIC]:
            old.unlink(missing_ok=True)

    def delay(self, recording: str, document: dict) -> float | None:
        """Seconds a person moved exactly these lines; None when nobody did."""
        return self._corrections().get(recording, FIRST_AUDIO, revision(document))

    def set_delay(self, recording: str, lines: str, seconds: object) -> bool:
        if type(seconds) not in (int, float) or not math.isfinite(seconds):  # type: ignore[arg-type]
            return False
        return self._corrections().set_manual(recording, FIRST_AUDIO, lines, round(float(seconds), 3))  # type: ignore[arg-type]
