"""Local lyric adjustments for a track or an exact recording, stream and timing revision."""
from __future__ import annotations

from pathlib import Path
import re

import fingerprint
import store

OFFSET_MAX_S = 5.0


class Offsets:
    """±5 s per-track sync nudge, stored per content_key."""

    def __init__(self, path: Path | None = None) -> None:
        self.path, self.d = (Path(path) if path else None), {}
        if self.path:
            try:
                self.d = {k: float(v) for k, v in store.Store(self.path).read().items()}
            except (OSError, ValueError, AttributeError, TypeError, OverflowError):
                pass

    def get(self, key: str) -> float:
        return self.d.get(key, 0.0)

    def set(self, key: str, seconds: float) -> float:
        v = max(-OFFSET_MAX_S, min(OFFSET_MAX_S, float(seconds)))
        if v == 0.0:
            self.d.pop(key, None)
        else:
            self.d[key] = round(v, 2)
        if len(self.d) > 5000:
            self.d.pop(next(iter(self.d)))
        self._save()
        return self.d.get(key, 0.0)

    def _save(self) -> None:
        if not self.path:
            return
        # Store.write is atomic, owner-only and never raises on a full or
        # read-only disk; a failed save must not crash the GTK handler.
        store.Store(self.path).write(self.d)


# Manual corrections are separate from automatic alignment candidates. A
# different recording, audio stream or timing revision must never inherit one.
MAX_MANUAL_TIMING_OFFSETS = 5000
MAX_MANUAL_TIMING_BYTES = 2 * 1024 * 1024
_TIMING_OFFSET_KEY = re.compile(r"sha256:[0-9a-f]{64}/(?:0|[1-9][0-9]{0,4})/sha256:[0-9a-f]{64}")


def _timing_offset_key(recording: str, stream: int, revision: str) -> str | None:
    if (not fingerprint.valid_exact_key(recording) or not fingerprint.valid_exact_key(revision)
            or type(stream) is not int or not 0 <= stream <= 65535):
        return None
    return f"{recording}/{stream}/{revision}"


def _valid_manual_offset(value: object) -> bool:
    return type(value) in (int, float) and -OFFSET_MAX_S <= value <= OFFSET_MAX_S


def _valid_manual_offsets(data: dict) -> bool:
    return len(data) <= MAX_MANUAL_TIMING_OFFSETS and all(
        isinstance(key, str) and _TIMING_OFFSET_KEY.fullmatch(key) and int(key.split("/")[1]) <= 65535
        and _valid_manual_offset(value) for key, value in data.items())


class _ManualOffsetRefused(Exception):
    pass


class ManualTimingOffsets:
    """Worker-side local corrections; positive seconds delay lyrics on the source clock.

    The caller supplies the exact authorised recording hash, absolute audio stream
    index and hash of the exact timing document (including timing/analysis revision).
    Use a dedicated owner-local store path; never call from playback/UI threads.
    Explicit zero is a saved correction; None means no usable matching record.
    Automatic analysis must not write to this store.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._storage = store.Store(self.path, schema=1)

    def _fits(self) -> bool:
        try:
            return self.path.is_file() and self.path.stat().st_size <= MAX_MANUAL_TIMING_BYTES
        except OSError:
            return False

    def _absent(self) -> bool:
        # Store may quarantine a malformed or future schema. Do not initialise
        # over that evidence or mistake an unreadable existing record for new data.
        for path in (self.path, self.path.with_name(self.path.name + ".corrupt"),
                     self.path.with_name(self.path.name + ".future")):
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            except OSError:
                return False
            return False
        return True

    def get(self, recording: str, stream: int, revision: str) -> float | None:
        key = _timing_offset_key(recording, stream, revision)
        if key is None or not self._fits():
            return None
        data = self._storage.read()
        if not _valid_manual_offsets(data) or key not in data:
            return None
        return float(data[key])

    def set_manual(self, recording: str, stream: int, revision: str, seconds: float) -> bool:
        """Persist only an explicit user edit; refuse at capacity rather than evict."""
        key = _timing_offset_key(recording, stream, revision)
        if key is None or not _valid_manual_offset(seconds) or not (self._fits() or self._absent()):
            return False
        missing = {"__missing__": True}

        def change(data: dict) -> None:
            if data == missing:
                if not self._absent():
                    raise _ManualOffsetRefused
                data.clear()
            if not _valid_manual_offsets(data) or (key not in data and len(data) >= MAX_MANUAL_TIMING_OFFSETS):
                raise _ManualOffsetRefused
            data[key] = float(seconds)

        try:
            return self._storage.update(change, default=missing)
        except _ManualOffsetRefused:
            return False
