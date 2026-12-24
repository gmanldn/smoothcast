"""Serve one file of a downloading torrent to the growing-file server (#8196).

Trusts only its own piece hashes. No GTK, process or network dependency.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import threading

from growing_file import VerifiedSparse
from torrent_frontier import MAX_BITFIELD, Control

MAX_PIECE = 16 * 1024 * 1024
MAX_WANTED = 4096               # outstanding demanded pieces; the oldest is forgotten
REFRESH_BYTES = 32 * 1024 * 1024  # hashing per refresh, so one poll stays short


def _read_regular(path: Path, pos: int, size: int,
                  expected: tuple[int, int] | None = None) -> tuple[bytes, tuple[int, int] | None]:
    """``(bytes, file identity)`` without following a link; b"" if unavailable or not ``expected``."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        if path.is_symlink():
            return b"", expected
        with os.fdopen(os.open(path, flags | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
            info = os.fstat(stream.fileno())
            identity = info.st_dev, info.st_ino
            if not stat.S_ISREG(info.st_mode) or expected not in (None, identity):
                return b"", expected
            stream.seek(pos)
            return stream.read(size), identity
    except OSError:
        return b"", expected


class ArrivingFile(VerifiedSparse):
    """One file of a downloading v1 torrent as a ``GrowingServer`` source (#8196).

    A byte is served only after the whole piece holding it matched the authenticated SHA-1, so
    sparse holes and unchecked peer data never leave. aria2's control file is not consulted: it
    lags the disk. A demanded piece is hashed at once; :meth:`refresh`, called while the download
    runs, retries the ones still missing. aria2 cannot be steered from here, so a missing range
    waits and then raises ``Stalled``. A piece shared with other files is hashed together with
    their bytes, given as ``neighbours`` (path, torrent offset, size); unless all are on disk and
    the whole piece matches, it stays unreadable. Neighbour bytes are never served.
    :meth:`close` before the file is moved or removed.
    """

    def __init__(self, path: Path, *, size: int, offset: int, torrent_size: int,
                 piece_length: int, piece_hashes: bytes, neighbours=(),
                 cancelled=lambda: False, active=lambda: True) -> None:
        self._closed = False
        self._cv = threading.Condition()
        super().__init__(size, offset, torrent_size, piece_length, control=self._snapshot,
                         read_at=self._read_file, demand=self._want,
                         active=lambda: not self._closed and active(), cancelled=cancelled,
                         changed=self._cv)
        pieces = -(-torrent_size // piece_length)
        if piece_length > MAX_PIECE or len(piece_hashes) != 20 * pieces \
                or (pieces + 7) // 8 > MAX_BITFIELD:
            raise ValueError("invalid torrent piece hashes")
        self._path, self._hashes = Path(path), bytes(piece_hashes)
        self._bits = bytearray((pieces + 7) // 8)
        self._wanted: dict[int, None] = {}
        self._identity: tuple[int, int] | None = None
        # The files sharing its first or last piece, in torrent order; a None path is the served one.
        low = offset // piece_length * piece_length
        high = -(-(offset + size) // piece_length) * piece_length
        self._files = sorted([(None, offset, size),
                              *(n for n in neighbours if n[1] < high and n[1] + n[2] > low)],
                             key=lambda item: item[1])

    def _snapshot(self) -> Control:
        piece_length, torrent_size = self._geometry
        return Control(piece_length, torrent_size, bytes(self._bits))

    def _read_file(self, pos: int, size: int) -> bytes:
        """Bytes of the same regular file seen first, never through a link; b"" if unavailable."""
        data, identity = _read_regular(self._path, pos, size, self._identity)
        self._identity = identity
        return data

    def _spans(self, index: int) -> list | None:
        """(path, position, length) parts making up one piece; None if the files leave a gap."""
        piece_length, torrent_size = self._geometry
        pos = index * piece_length
        end = min(pos + piece_length, torrent_size)
        spans = []
        for path, offset, size in self._files:
            low, high = max(pos, offset), min(end, offset + size)
            if low >= high:
                continue
            if low != pos:
                return None
            spans.append((path, low - offset, high - low))
            pos = high
        return spans if pos == end else None

    def _read_piece(self, spans) -> bytes | None:
        parts = []
        for path, pos, size in spans:
            data = (self._read_file(pos, size) if path is None
                    else _read_regular(path, pos, size)[0])
            if len(data) != size:
                return None
            parts.append(data)
        return b"".join(parts)

    def _want(self, pos: int, size: int) -> None:
        piece_length = self._geometry[0]
        pieces = range((self._offset + pos) // piece_length,
                       (self._offset + pos + size - 1) // piece_length + 1)
        with self._cv:
            for index in pieces:
                self._wanted[index] = None
            while len(self._wanted) > MAX_WANTED:
                del self._wanted[next(iter(self._wanted))]
        self._verify(pieces)

    def refresh(self) -> None:
        """Re-check demanded pieces that were missing; wake their readers."""
        with self._cv:
            wanted = list(self._wanted)
        self._verify(wanted, budget=REFRESH_BYTES)

    def _verify(self, pieces, *, budget: int | None = None) -> None:
        piece_length, torrent_size = self._geometry
        spent = 0
        for index in pieces:
            if not self._active() or self._cancelled():
                return
            count = min(piece_length, torrent_size - index * piece_length)
            byte, mask = index // 8, 0x80 >> index % 8
            spans = self._spans(index)
            with self._cv:
                if spans is None or self._bits[byte] & mask:
                    self._wanted.pop(index, None)
                    continue
                if budget is not None and spent and spent + count > budget:
                    return
            spent += count
            data = self._read_piece(spans)
            matched = (data is not None
                       and hashlib.sha1(data).digest() == self._hashes[index * 20:index * 20 + 20])
            with self._cv:
                if matched:
                    self._bits[byte] |= mask
                    self._wanted.pop(index, None)
                    self._cv.notify_all()
                elif index in self._wanted:  # to the back, so the budget reaches every piece
                    del self._wanted[index]
                    self._wanted[index] = None

    def close(self) -> None:
        """Fence every current and future read; call before moving or removing the file."""
        with self._cv:
            self._closed = True
            self._wanted.clear()
            self._cv.notify_all()
