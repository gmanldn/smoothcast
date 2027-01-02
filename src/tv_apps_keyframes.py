"""When a film's keyframes are shown, read from the index the file already carries.

A copied picture can only be cut at a keyframe, and a whole-film playlist needs every cut before
the first byte is made. Reading the index takes milliseconds on any film; only files without one
are read through once, for a bounded time.
"""
from __future__ import annotations

import array
import collections
import io
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO

import media_probe_runner
import media_tools
from tv_apps_media import Media

SCAN_SECONDS = 25.0                             # an app waits about this long for a playlist
MAX_SCAN_BYTES = 32 * 1024 * 1024
MAX_ELEMENTS = 200_000
MAX_INDEX = 8 * 1024 * 1024                     # largest index table read; ten hours of film need less
RETRY_SECONDS = 600.0                           # after a scan that did not finish, before the next
MAX_KEPT = 64
_lock = threading.Lock()
_kept: collections.OrderedDict[tuple, tuple[list[float] | None, float]] = collections.OrderedDict()    # (times, good until)


def keyframes(media: Media) -> list[float] | None:
    """Seconds from the start of the film, ascending; None when they cannot be known in time.

    Keyframes an edit list hides before the start are left out: a film cut without re-encoding.
    """
    video = media.first("Video")
    if media.path is None or video is None:
        return None
    try:
        seen = media.path.stat()
    except OSError:
        return None
    key = (str(media.path), seen.st_size, seen.st_mtime_ns)
    with _lock:
        if key in _kept and time.monotonic() < _kept[key][1]:
            _kept.move_to_end(key)
            return _kept[key][0]
    start = max(0.0, _seconds(media.facts.get("start_time")))
    stream: dict[str, Any] = next((s for s in media.facts.get("streams") or () if s.get("index") == video.inside), {})
    times: list[float] | None = None
    try:
        with media.path.open("rb") as film:
            head = film.read(12)
            if head[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip"):
                times = _mp4(film, stream.get("id"))
            elif head[:4] == b"\x1aE\xdf\xa3":
                videos = [s.get("index") for s in media.facts.get("streams") or () if s.get("codec_type") == "video"]
                times = _matroska(film, seen.st_size, videos.index(video.inside) if video.inside in videos else 0)
    except (OSError, ValueError, struct.error, IndexError, OverflowError):
        times = None                            # an odd index: read the film instead
    good_until = float("inf")
    if not times:
        times = _scan(media.path, video.inside)
        if times is None:                       # a busy machine, perhaps: not a fact about the film
            good_until = time.monotonic() + RETRY_SECONDS
    found = sorted({round(t - start, 6) for t in times if t - start > -0.005}) if times else None
    with _lock:
        _kept[key] = (found, good_until)
        while len(_kept) > MAX_KEPT:
            _kept.popitem(last=False)
    return found


def _seconds(value: object) -> float:
    try:
        return float(str(value))
    except ValueError:
        return 0.0


def _scan(path: Path, stream: int) -> list[float] | None:
    args = [media_tools.resolve_media_tool("ffprobe"), "-v", "error", "-select_streams", str(stream), "-show_entries",
            "packet=pts_time,flags", "-of", "csv=p=0", str(path)]
    try:
        result = media_probe_runner.in_background(media_probe_runner._ffprobe_cancellable, args, threading.Event(),
                                                  timeout=SCAN_SECONDS, max_stdout=MAX_SCAN_BYTES)
    except (OSError, media_probe_runner.StreamError, subprocess.SubprocessError):
        return None
    times = []
    for line in result.stdout.splitlines():
        when, _, flags = line.partition(",")
        if flags.startswith("K") and when not in ("", "N/A"):
            times.append(_seconds(when))
    return times if result.returncode == 0 or times else None


# -- MP4 and MOV ---------------------------------------------------------
def _atoms(film: BinaryIO, start: int, end: int) -> dict[bytes, list[tuple[int, int]]]:
    found: dict[bytes, list[tuple[int, int]]] = {}
    while start + 8 <= end:
        film.seek(start)
        size, kind = struct.unpack(">I4s", film.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", film.read(8))[0], 16
        elif size == 0:
            size = end - start
        if size < head:
            break
        found.setdefault(kind, []).append((start + head, min(end, start + size)))
        start += size
    return found


def _table(film: BinaryIO, span: tuple[int, int], width: int, code: str) -> array.array:
    """The rows of a counted table, ``width`` numbers each, as one flat array."""
    film.seek(span[0] + 4)
    count = struct.unpack(">I", film.read(4))[0]
    size = count * width * 4
    if size > min(MAX_INDEX, span[1] - span[0] - 8):
        raise ValueError("table larger than its box")
    rows = array.array(code)
    rows.frombytes(film.read(size))
    if sys.byteorder == "little":
        rows.byteswap()
    return rows


def _mp4(film: BinaryIO, wanted: object) -> list[float] | None:
    film.seek(0, 2)
    top = _atoms(film, 0, film.tell())
    if b"moov" not in top or b"moof" in top:
        return None
    moov = _atoms(film, *top[b"moov"][0])
    number = int(str(wanted), 16) if str(wanted).startswith("0x") else None
    for span in moov.get(b"trak", ()):
        trak = _atoms(film, *span)
        film.seek(trak[b"tkhd"][0][0])
        head = film.read(24)
        if struct.unpack_from(">I", head, 20 if head[0] else 12)[0] != number:
            continue
        return _mp4_track(film, trak, _clock(film, moov[b"mvhd"][0]))
    return None


def _clock(film: BinaryIO, span: tuple[int, int]) -> int:
    film.seek(span[0])
    head = film.read(24)
    return struct.unpack_from(">I", head, 20 if head[0] else 12)[0] or 1


def _mp4_track(film: BinaryIO, trak: dict, movie_rate: int) -> list[float] | None:
    media = _atoms(film, *trak[b"mdia"][0])
    rate = _clock(film, media[b"mdhd"][0])
    table = _atoms(film, *_atoms(film, *media[b"minf"][0])[b"stbl"][0])
    if b"stss" not in table:
        return None                             # every picture is one, or the file is made of fragments
    # Delays below zero and more than one edit are read differently by different players.
    delays = _table(film, table[b"ctts"][0], 2, "i") if b"ctts" in table else array.array("i")
    if len(delays) > 1 and min(delays[1::2]) < 0:
        return None
    late = 0.0
    if b"edts" in trak:
        edits = _atoms(film, *trak[b"edts"][0]).get(b"elst")
        late = _edit(film, edits[0], rate, movie_rate) if edits else 0.0
    steps = _table(film, table[b"stts"][0], 2, "I")
    keys = _table(film, table[b"stss"][0], 1, "I")
    times = []
    step = delay = 0                            # rows reached in each table
    step_first = delay_first = 1                # the first frame of that row
    clock = 0
    for key in keys:                            # ascending, so both tables are walked once
        while step < len(steps) and key >= step_first + steps[step]:
            clock += steps[step] * steps[step + 1]
            step_first += steps[step]
            step += 2
        while delay < len(delays) and key >= delay_first + delays[delay]:
            delay_first += delays[delay]
            delay += 2
        if step >= len(steps):
            return None
        shown = clock + (key - step_first) * steps[step + 1] + (delays[delay + 1] if delay < len(delays) else 0)
        times.append(shown / rate + late)
    return times


def _edit(film: BinaryIO, span: tuple[int, int], rate: int, movie_rate: int) -> float:
    """Seconds to add to a track's own times: an empty edit delays it, a normal one skips its start."""
    film.seek(span[0])
    version = film.read(4)[0]
    count = struct.unpack(">I", film.read(4))[0]
    late, played = 0.0, 0
    for _ in range(min(count, 16)):
        length, begin = struct.unpack(">Qq", film.read(16)) if version else struct.unpack(">Ii", film.read(8))
        film.read(4)
        if begin == -1:
            late += length / movie_rate
        else:
            late -= begin / rate
            played += 1
    if played > 1:
        raise ValueError("several edits")
    return late


# -- Matroska and WebM ---------------------------------------------------
def _number(film: BinaryIO, *, keep: bool) -> int:
    """A variable-length number; ``keep`` leaves its length marker in, as element ids are written."""
    first = film.read(1)
    if not first or not first[0]:
        raise ValueError("not an element")
    width = 9 - first[0].bit_length()
    value = first[0] if keep else first[0] & (0xFF >> width)
    for byte in film.read(width - 1):
        value = value << 8 | byte
    return value


def _elements(film: BinaryIO, start: int, end: int, most: int = MAX_ELEMENTS) -> list[tuple[int, int, int]]:
    found: list[tuple[int, int, int]] = []
    while start < end and len(found) < most:
        film.seek(start)
        kind, size = _number(film, keep=True), _number(film, keep=False)
        body = film.tell()
        if body + size > end:
            break                               # unknown length, or cut off: nothing after it is indexed
        found.append((kind, body, body + size))
        start = body + size
    return found


def _whole(film: BinaryIO, span: tuple[int, int]) -> int:
    film.seek(span[0])
    return int.from_bytes(film.read(min(8, span[1] - span[0])), "big")


def _matroska(film: BinaryIO, size: int, which: int) -> list[float] | None:
    film.seek(0)
    _number(film, keep=True)
    film.seek(_number(film, keep=False), 1)
    if _number(film, keep=True) != 0x18538067:
        return None
    _number(film, keep=False)
    base = film.tell()
    places: dict[int, tuple[int, int]] = {}
    for kind, low, high in _elements(film, base, size, 24):     # a cluster ends the useful part of the start
        if kind == 0x1F43B675:
            break
        places.setdefault(kind, (low, high))
        if kind == 0x114D9B74:
            for seek, slow, shigh in _elements(film, low, high):
                row = {k: (a, b) for k, a, b in _elements(film, slow, shigh)} if seek == 0x4DBB else {}
                if 0x53AB in row and 0x53AC in row:
                    film.seek(row[0x53AB][0])
                    name = int.from_bytes(film.read(4), "big")
                    film.seek(base + _whole(film, row[0x53AC]))
                    if _number(film, keep=True) == name and name not in places:
                        length = _number(film, keep=False)
                        places[name] = (film.tell(), min(size, film.tell() + length))
    if 0x1C53BB6B not in places or 0x1654AE6B not in places:
        return None
    if places[0x1C53BB6B][1] - places[0x1C53BB6B][0] > MAX_INDEX:
        return None
    scale = next((_whole(film, (a, b)) for k, a, b in _elements(film, *places[0x1549A966]) if k == 0x2AD7B1),
                 1_000_000) if 0x1549A966 in places else 1_000_000
    videos = []
    for kind, low, high in _elements(film, *places[0x1654AE6B]):
        track = {k: _whole(film, (a, b)) for k, a, b in _elements(film, low, high) if k in (0xD7, 0x83)} \
            if kind == 0xAE else {}             # its neighbour is a checksum, not a list of elements
        if track.get(0x83) == 1:
            videos.append(track.get(0xD7))
    if which >= len(videos):
        return None
    times = []
    low, high = places[0x1C53BB6B]
    film.seek(low)
    film = io.BytesIO(film.read(high - low))    # thousands of small reads follow
    marks = _elements(film, 0, high - low)
    if len(marks) >= MAX_ELEMENTS:
        return None                             # half an index would be worse than none
    for kind, low, high in marks:
        if kind != 0xBB:
            continue
        when, mine = None, False
        for part, a, b in _elements(film, low, high):
            if part == 0xB3:
                when = _whole(film, (a, b))
            elif part == 0xB7:
                mine = mine or any(k == 0xF7 and _whole(film, (c, d)) == videos[which] for k, c, d in _elements(film, a, b))
        if when is not None and mine:
            times.append(when * scale / 1e9)
    return times
