"""Validate a browser-reported MP4 top-level box map for early cast of index-at-end files (#2319).

The uploading page walks its own File's top-level box headers (8 or 16 bytes each) and reports
``[(type, offset, size), ...]``. Nothing the page says is trusted: the boxes must tile the file
exactly from byte 0, and a usable ``moov`` must lie inside it. The result says where the
container index is, so only that range is requested on demand while ``mdat`` streams in order.
Pure; no GTK, process or network dependency.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

MAX_BOXES = 256
MAX_MOOV_BYTES = 64 * 1024 * 1024
KNOWN = {"ftyp", "moov", "mdat", "free", "skip", "wide", "uuid", "pdin", "moof", "mfra", "styp", "sidx", "meta"}


@dataclass(frozen=True)
class IndexPlan:
    kind: str          # "faststart" (moov before mdat), "tail" (moov after mdat) or "unusable"
    moov_offset: int
    moov_size: int
    mdat_offset: int

    @property
    def needs_tail_fetch(self) -> bool:
        return self.kind == "tail"


UNUSABLE = IndexPlan("unusable", 0, 0, 0)


def plan(boxes: object, file_size: int) -> IndexPlan:
    """Return the validated plan, or ``UNUSABLE`` for any malformed, overlapping or oversized map."""
    if type(file_size) is not int or file_size <= 8 or not isinstance(boxes, (list, tuple)) \
            or not 0 < len(boxes) <= MAX_BOXES:
        return UNUSABLE
    position, moov, mdat = 0, None, None
    for entry in boxes:
        if not (isinstance(entry, (list, tuple)) and len(entry) == 3):
            return UNUSABLE
        kind, offset, size = entry
        if (not isinstance(kind, str) or len(kind) != 4 or kind not in KNOWN
                or type(offset) is not int or type(size) is not int
                or offset != position or size < (24 if kind == "uuid" else 8)
                or offset + size > file_size):
            return UNUSABLE
        if kind == "moov":
            if moov is not None or size > MAX_MOOV_BYTES:
                return UNUSABLE
            moov = (offset, size)
        elif kind == "mdat":
            if mdat is not None:
                return UNUSABLE
            mdat = offset
        position += size
    if position != file_size or moov is None or mdat is None:
        return UNUSABLE
    return IndexPlan("faststart" if moov[0] < mdat else "tail", moov[0], moov[1], mdat)


@dataclass(frozen=True)
class IndexDiscovery:
    """A candidate moov range or the next header needed; never a playback admission."""
    state: str  # "index", "need_header", "unusable"
    offset: int = 0
    size: int = 0


def discover_index(read_verified: Callable[[int, int], bytes | None],
                   file_size: int) -> IndexDiscovery:
    """Find moov by bounded top-level header reads, without reading media payloads.

    The reader MUST return exactly the requested verified bytes, or None when
    unavailable. Offsets are file-relative. An index result identifies a range
    to acquire and validate, not evidence that the index or media is playable.
    This also locates the initialisation moov of fragmented MP4 files.
    """
    unusable = IndexDiscovery("unusable")
    if type(file_size) is not int or not 8 <= file_size < 1 << 64:
        return unusable
    offset = 0
    for _ in range(MAX_BOXES):
        remaining = file_size - offset
        if remaining < 8:
            return unusable
        header = read_verified(offset, 8)
        if header is None:
            return IndexDiscovery("need_header", offset, 8)
        if len(header) != 8:
            return unusable
        size = int.from_bytes(header[:4], "big")
        kind = header[4:8]
        header_size = 8
        if size == 1:
            if remaining < 16:
                return unusable
            extended = read_verified(offset + 8, 8)
            if extended is None:
                return IndexDiscovery("need_header", offset + 8, 8)
            if len(extended) != 8:
                return unusable
            size = int.from_bytes(extended, "big")
            header_size = 16
        elif size == 0:
            size = remaining
        if kind == b"uuid":
            header_size += 16
        if not header_size <= size <= remaining:
            return unusable
        if kind == b"moov":
            if size > MAX_MOOV_BYTES:
                return unusable
            return IndexDiscovery("index", offset, size)
        offset += size
    return unusable


def movie_duration(read_verified: Callable[[int, int], bytes | None],
                   file_size: int) -> float | None:
    """Declared non-fragmented movie timeline, never evidence of playable samples.

    Walk only verified box headers and the mvhd clock. A fragmented movie,
    unknown duration, missing header or malformed index returns None.
    """
    index = discover_index(read_verified, file_size)
    if index.state != "index":
        return None
    header = read_verified(index.offset, 8)
    if header is None or len(header) != 8 or header[4:] != b"moov":
        return None
    pos = index.offset + (16 if int.from_bytes(header[:4], "big") == 1 else 8)
    end = index.offset + index.size
    duration = None
    for _ in range(MAX_BOXES):
        if pos == end:
            return duration
        if end - pos < 8:
            return None
        raw = read_verified(pos, 8)
        if raw is None or len(raw) != 8:
            return None
        size, kind = int.from_bytes(raw[:4], "big"), raw[4:]
        head = 8
        if size == 1:
            if end - pos < 16:
                return None
            extended = read_verified(pos + 8, 8)
            if extended is None or len(extended) != 8:
                return None
            size, head = int.from_bytes(extended, "big"), 16
        elif size == 0:
            size = end - pos
        if kind == b"uuid":
            head += 16
        if not head <= size <= end - pos or kind == b"mvex":
            return None
        if kind == b"mvhd":
            if duration is not None or size - head < 100:
                return None
            clock = read_verified(pos + head, 20)
            if clock is None or len(clock) != 20 or clock[1:4] != b"\x00" * 3:
                return None
            if clock[0] == 0:
                scale = int.from_bytes(clock[12:16], "big")
                ticks = int.from_bytes(clock[16:20], "big")
                unknown = (1 << 32) - 1
            elif clock[0] == 1 and size - head >= 112:
                clock = read_verified(pos + head, 32)
                if clock is None or len(clock) != 32:
                    return None
                scale = int.from_bytes(clock[20:24], "big")
                ticks = int.from_bytes(clock[24:32], "big")
                unknown = (1 << 64) - 1
            else:
                return None
            if not scale or not 0 < ticks < unknown:
                return None
            duration = ticks / scale
        pos += size
    return duration if pos == end else None
