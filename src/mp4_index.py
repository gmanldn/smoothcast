"""Validate a browser-reported MP4 top-level box map for early cast of index-at-end files (#2319).

The uploading page walks its own File's top-level box headers (8 or 16 bytes each) and reports
``[(type, offset, size), ...]``. Nothing the page says is trusted: the boxes must tile the file
exactly from byte 0, and a usable ``moov`` must lie inside it. The result says where the
container index is, so only that range is requested on demand while ``mdat`` streams in order.
Pure; no GTK, process or network dependency.
"""
from __future__ import annotations

from dataclasses import dataclass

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
                or offset != position or size < 8 or offset + size > file_size):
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
