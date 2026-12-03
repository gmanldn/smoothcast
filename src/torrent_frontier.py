"""How much of a downloading torrent file is playable? (#2364)

aria2c keeps a ``<name>.aria2`` control file next to a partial download. Its bitfield says
which pieces are verified. From it this module derives the contiguous prefix of one file
(what a growing-file reader may serve) and whether the tail block (an MP4 ``moov`` at the end,
MKV Cues) has arrived. Pure and defensive: malformed control data yields zero, never a guess.
No GTK, process or network dependency.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct

MAX_BITFIELD = 4 * 1024 * 1024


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


def contiguous_prefix(control: Control, file_offset: int, file_size: int) -> int:
    """Bytes of the file, from its start, whose every piece is verified."""
    if file_offset < 0 or file_size <= 0 or file_offset + file_size > control.total_length:
        return 0
    first = file_offset // control.piece_length
    end = file_offset + file_size
    index = first
    while index < control.pieces and control.have(index):
        index += 1
    reach = min(end, index * control.piece_length) if index < control.pieces else end
    return max(0, reach - file_offset)


def tail_ready(control: Control, file_offset: int, file_size: int, tail_bytes: int) -> bool:
    """True when every piece covering the last ``tail_bytes`` of the file is verified."""
    if file_size <= 0 or tail_bytes <= 0 or file_offset + file_size > control.total_length:
        return False
    start = file_offset + max(0, file_size - tail_bytes)
    last = (file_offset + file_size - 1) // control.piece_length
    return all(control.have(i) for i in range(start // control.piece_length, last + 1))
