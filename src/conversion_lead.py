"""Whether a film being converted for a browser still needs this computer's processor for itself (#8530).

A viewer cannot be further into the stream than the time since the conversion began, so the encoder's
newest whole piece, less that time, is how far ahead it is at the least. It writes into a small pipe and
stops as soon as the viewer takes no more, which may be after a few seconds of a detailed film. One that
mostly waits for its viewer, slow, paused or gone, has power to spare, however little it is ahead.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import math
import threading
import time
from typing import Any, Callable

AHEAD = 20.0    # seconds: with this much in hand other work cannot make the picture wait
SETTLE = 5.0    # seconds over which waiting for the viewer is averaged
MAX_BOX = 1 << 20  # an index larger than this is not one of ours


class Conversion:
    """One stream of pieces on its way to one viewer. Thread-safe."""

    def __init__(self, pid: object = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.pid = pid
        self._clock, self._lock = clock, threading.Lock()
        self._began = self._at = clock()
        self._waiting, self._waited = False, 0.0  # for the viewer: now, and which part of late
        self._head, self._skip = bytearray(), 0
        self._scale, self._made = 0, 0.0

    def took(self, data: bytes) -> None:
        """The encoder's next bytes: read the film time of each piece from its own index."""
        if self._skip < 0:
            return  # not a stream of pieces
        self._head += data
        while True:
            drop = min(self._skip, len(self._head))
            del self._head[:drop]
            self._skip -= drop
            if self._skip or len(self._head) < 8:
                return
            size, kind = int.from_bytes(self._head[:4], "big"), bytes(self._head[4:8])
            index = kind in (b"moov", b"moof")
            if size < 8 or (index and size > MAX_BOX):
                self._skip, self._head = -1, bytearray()
                return
            if index and len(self._head) < size:
                return
            if index:
                self._read(kind, bytes(self._head[:size]))
            self._skip = size

    def _read(self, kind: bytes, box: bytes) -> None:
        name = b"mdhd" if kind == b"moov" else b"tfdt"
        at = box.find(name) + 4
        if at < 4 or len(box) < at + 28:
            return
        long = box[at] == 1  # 64-bit times
        if kind == b"moov":
            at += 20 if long else 12
            self._scale = int.from_bytes(box[at:at + 4], "big")
        elif self._scale:  # where this piece begins: all before it is complete
            self._made = int.from_bytes(box[at + 4:at + (12 if long else 8)], "big") / self._scale

    def _settle(self) -> None:
        now = self._clock()
        kept = math.exp(-max(0.0, now - self._at) / SETTLE)
        self._waited = self._waited * kept + (1.0 - kept if self._waiting else 0.0)
        self._at = now

    @contextmanager
    def handing_over(self) -> Iterator[None]:
        """Around the write to the viewer, which takes long only when the viewer is the slower one."""
        with self._lock:
            self._settle()
            self._waiting = True
        try:
            yield
        finally:
            with self._lock:
                self._settle()
                self._waiting = False

    def lead(self) -> float:
        """Seconds of film made beyond where the viewer can be at most."""
        return self._made - (self._clock() - self._began)

    def needs_processor(self) -> bool:
        with self._lock:
            self._settle()
            return self._waited < 0.5 and self.lead() < AHEAD


_lock = threading.Lock()
_running: list[Conversion] = []


@contextmanager
def follow(process: Any) -> Iterator[Conversion]:
    """Count ``process`` as a conversion for a viewer for as long as this lasts."""
    conversion = Conversion(getattr(process, "pid", None))
    with _lock:
        _running.append(conversion)
    try:
        yield conversion
    finally:
        with _lock:
            _running.remove(conversion)


def running() -> list[Conversion]:
    with _lock:
        return list(_running)
