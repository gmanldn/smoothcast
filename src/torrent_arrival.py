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


class ArrivingFile(VerifiedSparse):
    """One file of a downloading v1 torrent as a ``GrowingServer`` source (#8196).

    A byte is served only after the whole piece holding it matched the authenticated SHA-1, so
    sparse holes and unchecked peer data never leave. aria2's control file is not consulted: it
    lags the disk. A demanded piece is hashed at once; :meth:`refresh`, called while the download
    runs, retries the ones still missing. aria2 cannot be steered from here, so a missing range
    waits and then raises ``Stalled``. Pieces shared with a neighbouring file cannot be hashed
    from this file alone and stay unreadable. :meth:`close` before the file is moved or removed.
    """

    def __init__(self, path: Path, *, size: int, offset: int, torrent_size: int,
                 piece_length: int, piece_hashes: bytes, cancelled=lambda: False,
                 active=lambda: True) -> None:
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

    def _snapshot(self) -> Control:
        piece_length, torrent_size = self._geometry
        return Control(piece_length, torrent_size, bytes(self._bits))

    def _read_file(self, pos: int, size: int) -> bytes:
        """Bytes of the same regular file seen first, never through a link; b"" if unavailable."""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            if self._path.is_symlink():
                return b""
            with os.fdopen(os.open(self._path, flags | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
                info = os.fstat(stream.fileno())
                identity = info.st_dev, info.st_ino
                if not stat.S_ISREG(info.st_mode) or self._identity not in (None, identity):
                    return b""
                self._identity = identity
                stream.seek(pos)
                return stream.read(size)
        except OSError:
            return b""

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
            start = index * piece_length - self._offset
            count = min(piece_length, torrent_size - index * piece_length)
            byte, mask = index // 8, 0x80 >> index % 8
            hashable = start >= 0 and start + count <= self.total
            with self._cv:
                if not hashable or self._bits[byte] & mask:
                    self._wanted.pop(index, None)
                    continue
                if budget is not None and spent and spent + count > budget:
                    return
            spent += count
            data = self._read_file(start, count)
            matched = (len(data) == count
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
