"""Captions hidden in the picture's own data (CEA-608), as American broadcasts and discs carry them.

FFmpeg can only take them out by decoding the whole film. Copying just the small units that hold them is
some hundred times quicker, so this reads the pairs of letters from those and has FFmpeg make text of them.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
import re

import media_tools
import store

# The units that can hold captions, by FFmpeg's numbers for each kind of video.
_UNITS = {"h264": "6", "hevc": "39", "mpeg2video": "178"}
FIELDS = (1, 2)
_LOOK, _LOOK_SECONDS, _READ_SECONDS = 90, 30.0, 900.0
_NO_TIME = -(1 << 62)        # how FFmpeg writes a time it does not know
_MARK = b"GA94\x03"
_MOST_BYTES = 64 * 1024 * 1024
_MOST_DATA = 512 * 1024 * 1024
_TIME_BASE = re.compile(r"^#tb 0: (\d+)/(\d+)", re.MULTILINE)

Run = Callable[[list[str], Path, float], tuple[bytes, bytes]]


def found(run: Run, film: Path, codec: str, duration: float, folder: Path) -> list[int]:
    """The fields that hold letters in the first minutes, or in the middle, of the film."""
    if codec not in _UNITS:
        return []
    starts = [0.0, duration / 2] if duration > 4 * _LOOK else [0.0]
    seen: set[int] = set()
    for start in starts:
        seen |= {field for _at, field, pair in spoken(_pairs(run, film, codec, folder, start, _LOOK)) if pair[0] & 127 >= 32}
    return sorted(seen)


def write(run: Run, film: Path, codec: str, folder: Path) -> None:
    """Put the captions of each field into *folder* as ``1.ass`` and ``2.ass``."""
    pairs = list(spoken(_pairs(run, film, codec, folder, 0.0, 0.0)))
    for field in FIELDS:
        rows = [(at, pair) for at, where, pair in pairs if where == field]
        if not rows:
            continue
        store.replace_bytes(folder / "words.scc", scc(rows).encode("ascii"), durable=False)
        run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "scc", "-i", "words.scc",
             "-c:s", "ass", "-fs", str(_MOST_BYTES), "-f", "ass", f"{field}.ass"], folder, _READ_SECONDS)


def scc(rows: list[tuple[float, bytes]]) -> str:
    """The pairs as a Scenarist file, which is the form FFmpeg reads."""
    lines: list[list] = []
    for at, pair in rows:
        frames = round(max(0.0, at) * 30)
        clock = f"{frames // 108000:02d}:{frames // 1800 % 60:02d}:{frames // 30 % 60:02d}:{frames % 30:02d}"
        if lines and lines[-1][0] == clock:
            lines[-1][1].append(pair.hex())
        else:
            lines.append([clock, [pair.hex()]])
    return "Scenarist_SCC V1.0\n" + "".join(f"\n{clock}\t{' '.join(pairs)}\n" for clock, pairs in lines)


def _pairs(run: Run, film: Path, codec: str, folder: Path, start: float, seconds: float) -> Iterator[tuple[float, int, bytes]]:
    """(second, field, two letters) in the order they are shown."""
    only = ["-c", "copy", "-bsf:v", f"filter_units=pass_types={_UNITS[codec]}"]
    part = ["-t", str(seconds)] if seconds else []
    # The same packets twice: their bytes, and the list of their times and sizes.
    run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-protocol_whitelist", "file",
         "-copyts", "-start_at_zero", *(["-ss", f"{start:.3f}"] if start else []), *part, "-i", f"file:{film}",
         "-map", "0:v:0", *only, "-fs", str(_MOST_DATA), "-f", "data", "units.bin",
         "-map", "0:v:0", *only, "-f", "framecrc", "units.txt",
         # A broadcast's zero is that of picture and sound together.
         "-map", "0:a?", "-c", "copy", "-f", "null", "-"], folder, _LOOK_SECONDS if seconds else _READ_SECONDS)
    listing = (folder / "units.txt").read_text(encoding="ascii", errors="replace")
    base = _TIME_BASE.search(listing)
    tick = int(base[1]) / int(base[2]) if base else 0.0
    rows = [[int(cell) for cell in line.split(",")[1:5]] for line in listing.splitlines() if not line.startswith("#")]
    units: list[tuple[float, bytes]] = []
    with open(folder / "units.bin", "rb") as data:
        for shown, (_decoded, _shown, _lasts, size) in zip(shown_at(rows), rows):
            units.append((shown * tick, data.read(size)))
    for name in ("units.txt", "units.bin"):
        (folder / name).unlink()
    for at, unit in sorted(units, key=lambda one: one[0]):
        yield from ((at, field, pair) for field, pair in letters(unit))


def spoken(pairs: Iterable[tuple[float, int, bytes]]) -> Iterator[tuple[float, int, bytes]]:
    """The pairs without the programme's name and rating, which broadcasts send between the captions."""
    aside: set[int] = set()
    for at, field, pair in pairs:
        first = pair[0] & 127
        if 0 < first < 16:          # begins, goes on with or ends such data
            aside.add(field)
            if first == 15:
                aside.discard(field)
            continue
        if 16 <= first < 32:      # an order for the captions ends it too
            aside.discard(field)
        if field not in aside:
            yield at, field, pair


def shown_at(rows: list[list[int]]) -> list[int]:
    """When each frame shows. Discs and bare files leave it out for frames that others are built on:
    such a frame shows when the next of its kind is decoded."""
    times, following = [0] * len(rows), 0
    for n in range(len(rows) - 1, -1, -1):
        decoded, shown, lasts, _size = rows[n]
        missing = shown <= _NO_TIME
        times[n] = (following or decoded + lasts) if missing else shown
        if missing or shown > decoded:
            following = decoded
    return times


def letters(unit: bytes) -> list[tuple[int, bytes]]:
    """(field, pair) for each pair in one frame's unit that says anything.

    H.264 marks some runs of zeros with a 3, but none can occur here: every third byte is at least 0xf8.
    """
    rows = []
    at = unit.find(_MARK)
    while at >= 0:
        body = unit[at + len(_MARK):at + len(_MARK) + 100]
        for n in range(body[0] & 31 if body else 0):
            triple = body[2 + 3 * n:5 + 3 * n]
            # Valid, one of the two old fields, and not the filler of two empty letters.
            if len(triple) == 3 and triple[0] & 4 and triple[0] & 3 < 2 and (triple[1] & 127 or triple[2] & 127):
                rows.append(((triple[0] & 3) + 1, triple[1:]))
        at = unit.find(_MARK, at + 1)
    return rows
