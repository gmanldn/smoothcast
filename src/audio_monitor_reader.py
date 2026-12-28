"""Incremental parser for the ``ametadata`` readings behind the live meters."""
from __future__ import annotations

import pathlib
import re
from typing import Protocol

FLOOR_DB = -60.0
# ``ametadata`` files can accumulate a multi-hour stream's records between
# polls. Consume them in bounded chunks so a burst (or a slow reader) cannot
# read an unbounded amount of text into memory at once. Normal astats records
# are tiny, so these limits never split a real record in practice.
_MAX_READ_BYTES = 64 * 1024
_MAX_PENDING_BYTES = 256 * 1024
_FRAME = re.compile(r"^frame:\d+\s+pts:-?\d+\s+pts_time:(-?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?)")
# astats metadata keys we care about (per-channel index 1=Left, 2=Right).
_KEYS = {
    "lavfi.astats.Overall.RMS_level": "rms",
    "lavfi.astats.Overall.Peak_level": "peak",
    "lavfi.astats.1.RMS_level": "l",
    "lavfi.astats.2.RMS_level": "r",
    "lavfi.astats.1.Peak_level": "pl",
    "lavfi.astats.2.Peak_level": "pr",
}


def _db(text: object) -> float:
    """Parse an astats dB value; silence/-inf clamps to the meter floor."""
    try:
        value = float(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return FLOOR_DB
    if value != value or value == float("-inf") or value <= FLOOR_DB:  # NaN / -inf
        return FLOOR_DB
    if value == float("inf"):
        return 0.0
    return max(FLOOR_DB, min(0.0, value))


class _Stream(Protocol):
    """A text file, or the meter's FIFO reader."""

    def read(self, size: int, /) -> str: ...

    def close(self) -> None: ...


class _Reader:
    """Incrementally parse ``ametadata=mode=print`` output into window records.

    A record is one ``frame:`` line plus the ``key=value`` lines that follow it;
    the next ``frame:`` line closes the previous record. ``poll`` consumes any
    newly written bytes; ``finish`` flushes the final record at EOF.
    """

    def __init__(self, path: pathlib.Path, pipe: _Stream | None = None) -> None:
        self.path = path
        self._fh: _Stream | None = pipe
        self._pending = ""
        self.records: list[dict] = []
        self._current: dict | None = None

    def poll(self) -> bool:
        """Read one bounded chunk; report whether any data was consumed."""
        if self._fh is None:
            try:
                self._fh = open(self.path, "r")
            except OSError:
                return False
        chunk = self._fh.read(_MAX_READ_BYTES)
        if not chunk:
            return False
        self._pending += chunk
        lines = self._pending.split("\n")
        self._pending = lines.pop()  # trailing fragment may be incomplete
        # A malformed stream without newlines must not grow the fragment
        # without bound; keep only the newest bytes and resynchronise on the
        # next complete record.
        if len(self._pending) > _MAX_PENDING_BYTES:
            self._pending = self._pending[-_MAX_PENDING_BYTES:]
        for line in lines:
            self._consume(line)
        return True

    def finish(self) -> None:
        if self._pending:
            self._consume(self._pending)
            self._pending = ""
        if self._current is not None:
            self.records.append(self._current)
            self._current = None

    def _consume(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        if line.startswith("frame:"):
            if self._current is not None:
                self.records.append(self._current)
            match = _FRAME.match(line)
            self._current = {"pts": float(match.group(1)) if match else 0.0}  # %g may print 1e-05
            return
        key, sep, raw = line.partition("=")
        field = _KEYS.get(key) if sep else None
        if field and self._current is not None:
            self._current[field] = _db(raw)

    def close(self) -> None:
        try:
            if self._fh:
                self._fh.close()
        except OSError:
            pass
        self._fh = None
