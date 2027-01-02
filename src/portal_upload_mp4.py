"""Incremental MP4 front-index scan for progressive upload casting."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

_MP4_SCAN_LIMIT = 64 * 1024 * 1024


@dataclass
class _Mp4IndexCursor:
    """Incremental front-index scan state for one growing upload."""
    offset: int = 0
    pending_end: int | None = None
    pending_is_moov: bool = False
    last_available: int = 0
    headers_read: int = 0


def _mp4_index_state(path: Path, cursor: _Mp4IndexCursor | None = None) -> bool | None:
    """True for complete front index, False for nonprogressive, None for pending bytes."""
    try:
        with open(path, "rb") as handle:
            available = os.fstat(handle.fileno()).st_size
            if cursor is None:
                cursor = _Mp4IndexCursor()
            # A failed append can truncate the partial back to its prior offset.
            # Cached boundaries past that point are no longer trustworthy.
            if available < cursor.last_available:
                cursor.offset = 0
                cursor.pending_end = None
                cursor.pending_is_moov = False
                cursor.headers_read = 0
            cursor.last_available = available
            if cursor.pending_end is not None:
                if cursor.pending_end > available:
                    return None
                if cursor.pending_is_moov:
                    # Keep the cursor at the moov header so a later admission
                    # retry sees the front index, not the following mdat.
                    cursor.pending_end = None
                    cursor.pending_is_moov = False
                    return True
                cursor.offset = cursor.pending_end
                cursor.pending_end = None
            scanned = cursor.offset
            handle.seek(scanned)
            while scanned < _MP4_SCAN_LIMIT:
                header = handle.read(8)
                cursor.headers_read += 1
                if len(header) < 8:
                    return None
                size = int.from_bytes(header[:4], "big")
                kind = header[4:8]
                header_len = 8
                if kind == b"mdat":
                    return False
                if size == 1:
                    extended = handle.read(8)
                    cursor.headers_read += 1
                    if len(extended) < 8:
                        return None
                    size = int.from_bytes(extended, "big")
                    header_len = 16
                if size < header_len or scanned + size > _MP4_SCAN_LIMIT:
                    return False
                if scanned + size > available:
                    cursor.pending_end = scanned + size
                    cursor.pending_is_moov = kind == b"moov"
                    return None
                if kind == b"moov":
                    return True
                handle.seek(size - header_len, os.SEEK_CUR)
                scanned += size
                cursor.offset = scanned
            return False
    except OSError:
        return False


def _mp4_index_at_front(path: Path) -> bool:
    """Only a fully received front index is safe for progressive playback."""
    return _mp4_index_state(path) is True


def _mp4_tail_index_layout(path: Path) -> tuple[int, int] | None:
    """(mdat offset, mdat size) when ``mdat`` precedes any ``moov``, else None.

    The index then sits after the media data, so only a browser-assisted range
    read can reach it early (#7784). Anything malformed, truncated, past the scan
    limit, or an mdat that runs to end of file (size 0) is not a usable layout.
    """
    try:
        with open(path, "rb") as handle:
            offset = 0
            while offset < _MP4_SCAN_LIMIT:
                header = handle.read(8)
                if len(header) < 8:
                    return None
                size = int.from_bytes(header[:4], "big")
                kind = header[4:8]
                header_len = 8
                if size == 1:
                    extended = handle.read(8)
                    if len(extended) < 8:
                        return None
                    size = int.from_bytes(extended, "big")
                    header_len = 16
                if size < header_len:
                    return None
                if kind == b"moov":
                    return None
                if kind == b"mdat":
                    return (offset, size)
                if offset + size > _MP4_SCAN_LIMIT:
                    return None
                handle.seek(size - header_len, os.SEEK_CUR)
                offset += size
            return None
    except OSError:
        return None
