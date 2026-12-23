"""Bounded sparse Matroska/WebM Segment Info duration discovery (RFC 9559)."""
from __future__ import annotations

import math
import struct

MAX_ELEMENTS = 256
EBML, SEGMENT = 0x1A45DFA3, 0x18538067
INFO, SEEK_HEAD = 0x1549A966, 0x114D9B74


class _Unknown(ValueError):
    pass


def segment_duration(read_verified, file_size: int) -> float | None:
    """Read declared Segment Duration, not playback readiness or a decode result.

    Follow only bounded, typed SeekHead references. Missing bytes, malformed
    elements and unknown-length clusters without usable references fail closed.
    """
    if type(file_size) is not int or file_size < 8:
        return None
    remaining = MAX_ELEMENTS

    def read(pos, size, end):
        if pos < 0 or size < 1 or pos + size > end:
            raise _Unknown
        data = read_verified(pos, size)
        if not isinstance(data, bytes) or len(data) != size:
            raise _Unknown
        return data

    def vint(pos, end, is_id=False):
        first = read(pos, 1, end)[0]
        if first == 0:
            raise _Unknown
        width = 9 - first.bit_length()
        if is_id and width > 4:
            raise _Unknown
        raw = read(pos, width, end)
        number = int.from_bytes(raw, "big")
        if is_id:
            return number, pos + width
        number &= (1 << (7 * width)) - 1
        return (None if number == (1 << (7 * width)) - 1 else number), pos + width

    def element(pos, end):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise _Unknown
        kind, pos = vint(pos, end, True)
        size, start = vint(pos, end)
        stop = end if size is None else start + size
        if stop > end:
            raise _Unknown
        return kind, start, stop, size is None

    def children(start, end):
        while start < end:
            kind, body, stop, unknown = element(start, end)
            if unknown:
                raise _Unknown
            yield kind, body, stop
            start = stop

    def uint(start, end):
        if not 1 <= end - start <= 8:
            raise _Unknown
        return int.from_bytes(read(start, end - start, end), "big")

    def info(start, end):
        scale, ticks = 1_000_000, None
        seen = set()
        for kind, body, stop in children(start, end):
            if kind not in (0x2AD7B1, 0x4489):
                continue
            if kind in seen:
                raise _Unknown
            seen.add(kind)
            if kind == 0x2AD7B1:
                scale = uint(body, stop)
            else:
                if stop - body not in (4, 8):
                    raise _Unknown
                ticks = struct.unpack(">f" if stop - body == 4 else ">d",
                                      read(body, stop - body, stop))[0]
        if not scale or ticks is None or not math.isfinite(ticks) or ticks <= 0:
            return None
        seconds = ticks * (scale / 1_000_000_000)
        return seconds if math.isfinite(seconds) and seconds > 0 else None

    try:
        kind, start, pos, unknown = element(0, file_size)
        if kind != EBML or unknown:
            return None
        doctypes = []
        for kind, body, stop in children(start, pos):
            if kind == 0x4282:
                if stop - body not in (4, 8):
                    return None
                doctypes.append(read(body, stop - body, stop))
        if doctypes not in ([b"matroska"], [b"webm"]):
            return None
        while pos < file_size:
            kind, segment, end, unknown = element(pos, file_size)
            if kind == SEGMENT:
                break
            if kind not in (0xEC, 0xBF) or unknown:
                return None
            pos = end
        else:
            return None

        visited: set[int] = set()

        def seek_info(start, stop):
            for kind, body, entry_end in children(start, stop):
                if kind != 0x4DBB:
                    continue
                target, offset = None, None
                for field, field_body, field_end in children(body, entry_end):
                    if field == 0x53AB:
                        if target is not None or field_end - field_body != 4:
                            raise _Unknown
                        target = uint(field_body, field_end)
                    elif field == 0x53AC:
                        if offset is not None:
                            raise _Unknown
                        offset = uint(field_body, field_end)
                if target not in (INFO, SEEK_HEAD) or offset is None:
                    continue
                location = segment + offset
                if not segment <= location < end:
                    raise _Unknown
                if target == SEEK_HEAD and location in visited:
                    continue
                actual, a, b, indefinite = element(location, end)
                if actual != target or indefinite:
                    raise _Unknown
                if target == INFO:
                    return info(a, b)
                if len(visited) < 2:
                    visited.add(location)
                    result = seek_info(a, b)
                    if result is not None:
                        return result
            return None

        pos = segment
        while pos < end:
            kind, body, stop, indefinite = element(pos, end)
            if indefinite:
                return None
            if kind == INFO:
                return info(body, stop)
            if kind == SEEK_HEAD and pos not in visited and len(visited) < 2:
                visited.add(pos)
                result = seek_info(body, stop)
                if result is not None:
                    return result
            pos = stop
    except _Unknown:
        return None
    return None
