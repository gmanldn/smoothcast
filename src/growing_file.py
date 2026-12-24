"""Growing-file reader for streaming ingest (#572): upload thread appends, playback thread reads up to a watermark.

Condition-based wake-ups (no busy loop), bounded reads, honest EOF, cancellation, stall and source-identity checks.
Also ``mp4_early_ready``: bounded top-level atom scan that refuses non-faststart MP4.
"""
from __future__ import annotations

import os
import struct
import threading
import time

MIN_READ, MAX_READ = 256 * 1024, 8 * 1024 * 1024


class Cancelled(Exception):
    pass


class Stalled(Exception):
    """Source device went quiet longer than the bounded wait."""


class Superseded(Exception):
    """The source file changed or a newer session replaced this one."""


class Growing:
    def __init__(self, path: str, total: int, identity: str, *, clock=time.monotonic) -> None:
        self.path, self.total, self.identity, self.clock = path, int(total), identity, clock
        self.mark = 0
        self.cancelled = False
        self.superseded = False
        self.complete = False
        self.last_write = clock()
        self.cv = threading.Condition()
        open(path, "ab").close()

    # ---- producer
    def append(self, data: bytes, offset: int, identity: str) -> int:
        """Append at the exact watermark; duplicate/overlapping retries are trimmed, gaps refused."""
        with self.cv:
            if identity != self.identity:
                self.superseded = True
                self.cv.notify_all()
                raise Superseded("source changed")
            if self.cancelled:
                raise Cancelled()
            if self.superseded:
                raise Superseded("source changed")
            if offset < 0:
                raise ValueError("negative offset")
            if offset > self.mark:
                raise ValueError(f"gap: have {self.mark}, got offset {offset}")
            skip = self.mark - offset
            data = data[skip:]
            if self.mark + len(data) > self.total:
                raise ValueError("past declared size")
            if data:
                with open(self.path, "r+b") as f:
                    f.seek(self.mark)
                    f.write(data)
                self.mark += len(data)
                # Retransmissions are not new progress. Do not extend the
                # stall deadline or wake readers unless the watermark moves.
                self.last_write = self.clock()
                self.complete = self.mark == self.total
                self.cv.notify_all()
            return self.mark

    def cancel(self) -> None:
        with self.cv:
            self.cancelled = True
            self.cv.notify_all()

    # ---- consumer
    def read(self, pos: int, n: int, *, wait: float = 10.0, stall: float = 30.0) -> bytes:
        """Block until bytes at ``pos`` exist, up to ``wait`` per call. b'' only at the true end of the file.
        Raises Stalled when the source has been silent for ``stall`` seconds, so the UI can say 'Waiting for source device'."""
        pos = int(pos)
        if pos < 0:
            raise ValueError("negative read position")
        n = max(1, min(int(n), MAX_READ))
        deadline = self.clock() + wait
        with self.cv:
            while True:
                if self.cancelled:
                    raise Cancelled()
                if self.superseded:
                    raise Superseded("source changed")
                if pos >= self.total:
                    return b""
                if pos < self.mark:
                    n = min(n, self.mark - pos)
                    break
                if self.clock() - self.last_write >= stall:
                    raise Stalled()
                left = deadline - self.clock()
                if left <= 0:
                    raise Stalled()
                self.cv.wait(min(left, 0.25))
        with open(self.path, "rb") as f:
            f.seek(pos)
            data = f.read(n)
        if not data:
            # The watermark says bytes exist; an empty read means the backing file
            # shrank. Never report that as a clean EOF (silent truncation).
            raise Superseded("source file shorter than received watermark")
        return data

    def seekable_to(self, pos: int) -> bool:
        """Honest seek: only within what has arrived (or after completion)."""
        return self.complete or 0 <= pos < self.mark

    def state(self) -> dict:
        return {"received": self.mark, "total": self.total, "complete": self.complete,
                "waiting_for_source": not self.complete and self.clock() - self.last_write > 10}


def mp4_early_ready(head: bytes, have: int, limit: int = 16 * 1024 * 1024) -> str:
    """'ready' when moov precedes mdat inside the bytes received; 'wait' if undecided; 'finish_first' otherwise."""
    pos = 0
    while pos + 8 <= len(head) and pos < limit:
        size, kind = struct.unpack(">I4s", head[pos:pos + 8])
        if size == 1:
            if pos + 16 > len(head):
                return "wait"
            size = struct.unpack(">Q", head[pos + 8:pos + 16])[0]
        elif size == 0:
            size = None
        if kind == b"moov":
            if size is None or size < 8:
                return "finish_first"  # moov to EOF or malformed: only decidable once complete
            return "ready" if pos + size <= have else "wait"
        if kind == b"mdat":
            return "finish_first"
        if size is None or size < 8:
            return "finish_first"
        pos += size
    return "wait" if have < limit else "finish_first"


def cleanup(g: Growing, consumers: int) -> bool:
    """Remove the file only after active consumers release it."""
    if consumers > 0:
        return False
    try:
        os.unlink(g.path)
    except FileNotFoundError:
        pass
    return True


def recover(path: str, total: int, mark_known: int) -> str:
    """After restart a partial file is never republished as complete."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return "missing"
    return "complete" if size == total and mark_known == total else "partial"


class VerifiedSparse:
    """GrowingServer-compatible reader for independently verified torrent pieces.

    The engine supplies a generation-scoped control snapshot, positional read,
    demand callback and condition. Publish piece verification, invalidation and
    generation changes under that same condition and notify readers. Backing
    bytes must remain immutable while verified and the condition is held.
    Callbacks under the condition must be bounded and must not reacquire it.
    The demand callback runs outside it and must itself fence stale generations.
    """

    def __init__(self, total, file_offset, torrent_size, piece_length, *,
                 control, read_at, demand, active, cancelled, changed):
        if (any(type(n) is not int for n in (total, file_offset, torrent_size, piece_length))
                or total <= 0 or file_offset < 0 or file_offset + total > torrent_size
                or not 0 < piece_length <= 1 << 30):
            raise ValueError("invalid torrent file geometry")
        self.total, self._offset = total, file_offset
        self._geometry = piece_length, torrent_size
        self._control, self._read_at, self._demand = control, read_at, demand
        self._active, self._cancelled, self._changed = active, cancelled, changed

    def _check(self):
        if self._cancelled():
            raise Cancelled()
        if not self._active():
            raise Superseded("torrent generation changed")

    def _read_locked(self, pos, n):
        from torrent_frontier import range_ready

        self._check()
        control = self._control()
        if control is None or (control.piece_length, control.total_length) != self._geometry:
            return None
        if not range_ready(control, self._offset, self.total, pos, n):
            return None
        data = self._read_at(pos, n)
        self._check()
        if not isinstance(data, bytes) or len(data) != n:
            raise Superseded("verified torrent bytes unavailable")
        return data

    def read_verified(self, pos: int, n: int) -> bytes | None:
        """Nonblocking metadata read: exact verified bytes or None, never sparse holes."""
        if (type(pos) is not int or type(n) is not int or pos < 0
                or not 0 < n <= MAX_READ or pos + n > self.total):
            raise ValueError("invalid metadata read range")
        with self._changed:
            return self._read_locked(pos, n)

    def read(self, pos: int, n: int, *, wait: float = 10.0, stall: float = 30.0) -> bytes:
        """Demand missing bytes once, wait boundedly; EOF only at the declared end."""
        import math

        if type(pos) is not int or type(n) is not int or pos < 0 or n <= 0:
            raise ValueError("invalid torrent read range")
        if not all(math.isfinite(t) and t >= 0 for t in (wait, stall)):
            raise ValueError("invalid torrent read timeout")
        deadline = time.monotonic() + min(wait, stall)
        requested = False
        while True:
            with self._changed:
                self._check()
                if pos >= self.total:
                    return b""
                n = min(n, MAX_READ, self.total - pos)
                data = self._read_locked(pos, n)
                if data is not None:
                    return data
                left = deadline - time.monotonic()
                if requested:  # demand first: a late reader must still register the range
                    if left <= 0:
                        raise Stalled("verified torrent range not yet available")
                    self._changed.wait(min(left, 0.1))
                    continue
            self._demand(pos, n)
            requested = True
