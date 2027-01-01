"""Lyrics a song file carries in its own tags, read without a tag library.

ffprobe reports the text ones (ID3 USLT, Vorbis LYRICS/SYNCEDLYRICS, MP4 lyr) but not ID3's
timed frame, SYLT, so that one is read here. Everything is bounded; damaged tags read as none.
"""
from __future__ import annotations

from collections.abc import Iterator

MAX_TAG = 32 * 1024 * 1024  # a tag is mostly cover pictures; the lyrics are a few kilobytes
MAX_FRAME = 512 * 1024
MAX_ENTRIES = 20000
_CODECS = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}
_LINE_BREAKS = ("\n", "\r")
MILLISECONDS = 2
LYRICS, TRANSCRIPT = 1, 2


def _syncsafe(data: bytes) -> int:
    return sum((byte & 0x7F) << shift for byte, shift in zip(data, (21, 14, 7, 0)))


def id3_size(head: bytes) -> int:
    """Whole length of the ID3v2.3/2.4 tag that starts with these ten bytes, or 0."""
    if len(head) < 10 or head[:3] != b"ID3" or head[3] not in (3, 4):
        return 0
    size = 10 + _syncsafe(head[6:10])
    return size if size <= MAX_TAG else 0


def _frames(tag: bytes) -> Iterator[tuple[bytes, bytes]]:
    version, flags, body = tag[3], tag[5], tag[10:]
    if flags & 0x80 and version == 3:
        body = body.replace(b"\xff\x00", b"\xff")
    at = 0
    if flags & 0x40:  # extended header; its size counts itself only in 2.4
        at = _syncsafe(body[:4]) if version == 4 else 4 + int.from_bytes(body[:4], "big")
    while at + 10 <= len(body) and body[at:at + 4].isalnum():
        name, size = body[at:at + 4], body[at + 4:at + 8]
        length = _syncsafe(size) if version == 4 else int.from_bytes(size, "big")
        data = body[at + 10:at + 10 + length]
        coding = body[at + 9]
        at += 10 + length
        if version == 4:
            if coding & 0x01:  # a data length precedes the frame
                data = data[4:]
            if coding & 0x02:
                data = data.replace(b"\xff\x00", b"\xff")
        if not coding & (0x0C if version == 4 else 0xC0):  # neither compressed nor encrypted
            yield name, data


def _text(data: bytes, at: int, coding: int) -> tuple[str, int]:
    """One terminated string from ``at``, and where the next item starts."""
    wide = coding in (1, 2)
    end = at
    while True:
        end = data.find(b"\0\0" if wide else b"\0", end)
        if end < 0:
            raise ValueError("unterminated text")
        if not wide or (end - at) % 2 == 0:
            break
        end += 1
    raw = data[at:end]
    # Only the first string of a UTF-16 frame has to carry the byte order mark.
    codec = _CODECS[coding] if coding != 1 or raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-16-le"
    return raw.decode(codec).lstrip("\ufeff"), end + (2 if wide else 1)


def _entries(data: bytes) -> list[tuple[float, str]]:
    coding, unit, kind = data[0], data[4], data[5]
    if coding not in _CODECS or unit != MILLISECONDS or kind not in (LYRICS, TRANSCRIPT):
        return []
    _description, at = _text(data, 6, coding)
    found: list[tuple[float, str]] = []
    while at < len(data) and len(found) < MAX_ENTRIES:
        text, at = _text(data, at, coding)
        if at + 4 > len(data):
            return []
        found.append((int.from_bytes(data[at:at + 4], "big") / 1000.0, text))
        at += 4
    return found


def _grouped(entries: list[tuple[float, str]]) -> list[dict]:
    """A syllable that starts a line begins with a line break; without any, each entry is a line."""
    by_word = any(text.startswith(_LINE_BREAKS) for _t, text in entries)
    lines: list[dict] = []
    for t, text in entries:
        if not by_word:
            lines.append({"t": t, "text": text.strip(), "words": []})
            continue
        if text.startswith(_LINE_BREAKS) or not lines:
            lines.append({"t": t, "text": "", "words": []})
        lines[-1]["words"].append({"t": t, "text": text.strip("\r\n")})
    for line in lines if by_word else []:
        line["text"] = "".join(word["text"] for word in line["words"])
    return lines


def timed_frame(tag: bytes) -> list[dict]:
    """Lines of the first usable SYLT frame of a complete ID3v2 tag; [] if there is none."""
    if not id3_size(tag[:10]):
        return []
    for name, data in _frames(tag):
        if name != b"SYLT" or not 8 < len(data) <= MAX_FRAME:
            continue
        try:
            lines = _grouped(_entries(data))
        except (ValueError, IndexError):  # UnicodeDecodeError included
            continue
        if any(line["text"] for line in lines):
            return lines
    return []


def texts(probed: object) -> list[str]:
    """Lyric texts in ffprobe's JSON for one file, the ones meant to be timed first."""
    if not isinstance(probed, dict):
        return []
    streams = probed.get("streams")
    holders = [probed.get("format"), *(streams if isinstance(streams, list) else [])]
    found: list[tuple[int, str]] = []
    for holder in holders:
        tags = holder.get("tags") if isinstance(holder, dict) else None
        for key, value in tags.items() if isinstance(tags, dict) else ():
            name = str(key).lower().replace(" ", "").replace("_", "")
            if (name.startswith(("lyrics", "syncedlyrics", "unsyncedlyrics")) and isinstance(value, str)
                    and value.strip() and len(value) <= MAX_FRAME):
                found.append((0 if name.startswith("synced") else 1, value))
    return [value for _rank, value in sorted(found, key=lambda item: item[0])]
