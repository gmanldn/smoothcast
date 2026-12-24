"""How much of a downloading torrent file is playable? (#2364)

aria2c keeps a ``<name>.aria2`` control file next to a partial download. Its bitfield says
which pieces are verified. From it this module derives the contiguous prefix of one file
(what a growing-file reader may serve) and whether the tail block (an MP4 ``moov`` at the end,
MKV Cues) has arrived. Defensive: malformed control data yields zero, never a guess.
:class:`ArrivingFile` serves a partial download to the growing-file server, trusting only its own
piece hashes. No GTK, process or network dependency.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import struct
import threading

from growing_file import VerifiedSparse

MAX_BITFIELD = 4 * 1024 * 1024
MAX_PIECE = 16 * 1024 * 1024
MAX_WANTED = 4096               # outstanding demanded pieces; the oldest is forgotten
REFRESH_BYTES = 32 * 1024 * 1024  # hashing per refresh, so one poll stays short


@dataclass(frozen=True)
class Control:
    piece_length: int
    total_length: int
    bitfield: bytes

    @property
    def pieces(self) -> int:
        return -(-self.total_length // self.piece_length)

    def have(self, index: int) -> bool:
        if not 0 <= index < self.pieces:
            return False
        byte, bit = divmod(index, 8)
        return byte < len(self.bitfield) and bool(self.bitfield[byte] & (0x80 >> bit))


def parse_control(data: bytes) -> Control | None:
    """Parse an aria2 control file (big-endian); None if it is not one we understand."""
    try:
        version, extension, hash_length = struct.unpack_from(">HII", data, 0)
        if version != 1 or hash_length > 64:
            return None
        pos = 10 + hash_length
        piece_length, total_length, _upload, bitfield_length = struct.unpack_from(">IQQI", data, pos)
        pos += 24
        if (not 0 < piece_length <= 1 << 30 or total_length <= 0 or bitfield_length > MAX_BITFIELD
                or pos + bitfield_length > len(data)
                or bitfield_length < -(-(-(-total_length // piece_length)) // 8)):
            return None
        return Control(piece_length, total_length, bytes(data[pos:pos + bitfield_length]))
    except struct.error:
        return None


def piece_span(control: Control, file_offset: int, file_size: int,
               offset: int, size: int) -> range | None:
    """Map a nonempty file-relative range to torrent-global pieces; reject invalid bounds."""
    if (any(type(n) is not int for n in (file_offset, file_size, offset, size))
            or control.piece_length <= 0 or file_offset < 0 or file_size <= 0
            or file_offset + file_size > control.total_length or offset < 0
            or size <= 0 or offset + size > file_size):
        return None
    first = (file_offset + offset) // control.piece_length
    last = (file_offset + offset + size - 1) // control.piece_length
    return range(first, last + 1)


def range_ready(control: Control, file_offset: int, file_size: int,
                offset: int, size: int) -> bool:
    """True only when every piece covering the requested range has been verified."""
    pieces = piece_span(control, file_offset, file_size, offset, size)
    return pieces is not None and all(control.have(i) for i in pieces)


def contiguous_prefix(control: Control, file_offset: int, file_size: int) -> int:
    """Bytes of the file, from its start, whose every piece is verified."""
    pieces = piece_span(control, file_offset, file_size, 0, file_size)
    if pieces is None:
        return 0
    for index in pieces:
        if not control.have(index):
            return max(0, index * control.piece_length - file_offset)
    return file_size


def tail_ready(control: Control, file_offset: int, file_size: int, tail_bytes: int) -> bool:
    """True when every piece covering the last ``tail_bytes`` of the file is verified."""
    if type(tail_bytes) is not int or tail_bytes <= 0 or type(file_size) is not int:
        return False
    size = min(file_size, tail_bytes)
    return range_ready(control, file_offset, file_size, file_size - size, size)


def read_playable(control_path: Path, file_offset: int, file_size: int, tail_bytes: int) -> tuple[int, bool]:
    """``(contiguous_prefix_bytes, tail_ready)`` from aria2's control file; ``(0, False)`` if it is
    missing, a symlink, oversized or unparseable (a half-written file is normal mid-download)."""
    try:
        if control_path.is_symlink() or control_path.stat().st_size > MAX_BITFIELD + 4096:
            return 0, False
        control = parse_control(control_path.read_bytes())
    except OSError:
        return 0, False
    if control is None:
        return 0, False
    return (contiguous_prefix(control, file_offset, file_size),
            tail_ready(control, file_offset, file_size, tail_bytes))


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
