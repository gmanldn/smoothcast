"""Captions hidden in the picture's own data (CEA-608), as American broadcasts and DVDs carry them.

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
SERVICES = {1: "Closed captions", 3: "Closed captions 2", 2: "Closed captions 3", 4: "Closed captions 4"}      # in their usual order
UNREAD = 0
_PAGES, _CAPTIONS = (0x2a, 0x2b), (0x20, 0x25, 0x26, 0x27, 0x29)        # orders that begin a page of text, or captions
_LOOK, _LOOK_SECONDS, _READ_SECONDS = 90, 30.0, 900.0
_GENTLE, _GENTLE_SECONDS = 2, 120.0   # beside a film that plays: read at twice its own pace, and so for longer
_NO_TIME = -(1 << 62)        # how FFmpeg writes a time it does not know
_MARK = b"GA94\x03"
_DISC_MARK = b"CC\x01\xf8"
_FRAME = 1001 / 30000
TRACK = "eia_608"        # FFmpeg's name for captions kept as a track of their own
_MOST_BYTES = 64 * 1024 * 1024
_MOST_DATA = 512 * 1024 * 1024
_TIME_BASE = re.compile(r"^#tb 0: (\d+)/(\d+)", re.MULTILINE)

Run = Callable[[list[str], Path, float], tuple[bytes, bytes]]


def possible(codec: str) -> bool:
    """Whether a picture of this kind can carry captions that are looked for here."""
    return codec in _UNITS


def found(run: Run, film: Path, codec: str, duration: float, folder: Path, *, gently: bool = False) -> list[int]:
    """The services that hold letters in the first minutes, or in the middle, of the film.

    *gently* is for a film that is being played, perhaps from a slow disk, and nobody waits for the answer.
    Only ``UNREAD`` when it has nothing but the newer kind of captions (CEA-708), which FFmpeg cannot read.
    """
    if not possible(codec):
        return []
    starts = [0.0, duration / 2] if duration > 4 * _LOOK else [0.0]
    seen: set[int] = set()
    newer = False
    for start in starts:
        pairs = _pairs(run, film, codec, folder, start, _LOOK, _GENTLE if gently else 0)
        newer = newer or any(field == UNREAD for _at, field, _pair in pairs)
        seen |= {service for _at, service, pair in spoken(pairs) if pair[0] & 127 >= 32}
    return [service for service in SERVICES if service in seen] or ([UNREAD] if newer else [])


def write(run: Run, film: Path, codec: str, folder: Path, *, pace: float = 0.0, limit: float = 0.0) -> None:
    """Put the captions of each service into *folder* as ``1.ass`` to ``4.ass``.

    It reads the whole film: at *pace* times its own speed, or as fast as it can; for *limit* seconds at most."""
    pairs = list(spoken(_pairs(run, film, codec, folder, 0.0, 0.0, pace, limit)))
    for service in SERVICES:
        rows = [(at, pair) for at, where, pair in pairs if where == service]
        if not rows:
            continue
        store.replace_bytes(folder / "words.scc", scc(rows).encode("ascii"), durable=False)
        run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "scc", "-i", "words.scc",
             "-c:s", "ass", "-fs", str(_MOST_BYTES), "-f", "ass", f"{service}.ass"], folder, _READ_SECONDS)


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


def _pairs(run: Run, film: Path, codec: str, folder: Path, start: float, seconds: float,
           pace: float = 0, limit: float = 0.0) -> list[tuple[float, int, bytes]]:
    """(second, field, two letters) in the order they are shown."""
    only = ["-c", "copy", "-bsf:v", f"filter_units=pass_types={_UNITS[codec]}"]
    part = ["-t", str(seconds)] if seconds else []
    # The same packets twice: their bytes, and the list of their times and sizes.
    run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-protocol_whitelist", "file",
         "-copyts", "-start_at_zero", *(["-ss", f"{start:.3f}"] if start else []), *(["-readrate", f"{pace:g}"] if pace else []), *part, "-i", f"file:{film}",
         "-map", "0:v:0", *only, "-fs", str(_MOST_DATA), "-f", "data", "units.bin",
         "-map", "0:v:0", *only, "-f", "framecrc", "units.txt",
         # A broadcast's zero is that of picture and sound together.
         "-map", "0:a?", "-c", "copy", "-f", "null", "-"], folder,
        limit or (_READ_SECONDS if not seconds else _GENTLE_SECONDS if pace else _LOOK_SECONDS))
    listing = (folder / "units.txt").read_text(encoding="ascii", errors="replace")
    base = _TIME_BASE.search(listing)
    tick = int(base[1]) / int(base[2]) if base else 0.0
    rows = [[int(cell) for cell in line.split(",")[1:5]] for line in listing.splitlines() if not line.startswith("#")]
    found: list[tuple[float, int, bytes]] = []
    with open(folder / "units.bin", "rb") as data:
        for shown, (decoded, _shown, lasts, size) in zip(shown_at(rows), rows):
            unit = data.read(size)
            found += [(shown * tick, field, pair) for field, pair in letters(unit)]
            if any(kind & 7 == 7 and pair[0] & 63 > 1 for kind, pair in _triples(unit)):       # begins a packet that holds something
                found.append((shown * tick, UNREAD, b""))
            found += [((decoded + lasts) * tick + late, field, pair) for late, field, pair in disc_letters(unit)]
    for name in ("units.txt", "units.bin"):
        (folder / name).unlink()
    # A pair whose eighth bits are wrong is damaged, or filler that a disc maker left in.
    return sorted((one for one in found if one[2] == bytes(_odd(byte & 127) for byte in one[2])), key=lambda one: one[0])


def spoken(pairs: Iterable[tuple[float, int, bytes]]) -> Iterator[tuple[float, int, bytes]]:
    """(second, service, pair) of the captions alone. Each field carries two services, often two languages:
    1 and 3 in the first field, 2 and 4 in the second.

    An order says which of the two it and the letters after it belong to. The programme's name and rating,
    and pages of text that are not captions, travel between them and are left out.
    """
    service, aside = {1: 1, 2: 1}, {1: "", 2: ""}
    for at, field, pair in pairs:
        if field == UNREAD:
            continue
        first, second = pair[0] & 127, pair[1] & 127
        if 0 < first < 16:          # begins, goes on with or ends the programme's data
            aside[field] = "" if first == 15 else "data"
            continue
        if 16 <= first < 32:
            service[field] = 2 if first & 8 else 1
            chooses = first & 0x76 == 0x14
            if chooses and second in _PAGES:
                aside[field] = "page"
            elif aside[field] == "data" or (chooses and second in _CAPTIONS):
                aside[field] = ""
            pair = bytes([_odd(first & ~8), pair[1]])       # FFmpeg takes both for one, so each is written as a first
        if not aside[field]:
            yield at, field + 2 * service[field] - 2, pair


def _odd(byte: int) -> int:
    """With the eighth bit that a decoder checks."""
    return byte | (0 if byte.bit_count() % 2 else 128)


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
    # Valid, one of the two old fields, and not the filler of two empty letters.
    return [((kind & 3) + 1, pair) for kind, pair in _triples(unit) if kind & 4 and kind & 3 < 2 and (pair[0] & 127 or pair[1] & 127)]


def _triples(unit: bytes) -> Iterator[tuple[int, bytes]]:
    at = unit.find(_MARK)
    while at >= 0:
        body = unit[at + len(_MARK):at + len(_MARK) + 100]
        for n in range(body[0] & 31 if body else 0):
            triple = body[2 + 3 * n:5 + 3 * n]
            if len(triple) == 3:
                yield triple[0], triple[1:]
        at = unit.find(_MARK, at + 1)


def disc_letters(unit: bytes) -> list[tuple[float, int, bytes]]:
    """(seconds after the first frame, field, pair) as a DVD writes them: for a whole group of frames at once."""
    at = unit.find(_DISC_MARK)
    if at < 0:
        return []
    body, rows = unit[at + len(_DISC_MARK):], []
    first = 1 if body[:1] >= b"\x80" else 2                       # the field that opens each frame
    for n in range(1, min(len(body), 6 * 64) - 2, 3):
        pair = body[n + 1:n + 3]
        if body[n] & 0xfe != 0xfe:
            break
        if pair[0] & 127 or pair[1] & 127:
            rows.append((n // 6 * _FRAME, 3 - first if n // 3 % 2 else first, pair))
    return rows


def write_track(run: Run, film: Path, stream: int, folder: Path) -> None:
    """Put captions kept as a track of their own (QuickTime) into *folder* as ``1.ass``."""
    run([media_tools.resolve_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist", "file",
         "-i", f"file:{film}", "-map", f"0:{stream}", "-c:s", "ass", "-fs", str(_MOST_BYTES), "-f", "ass", "1.ass"], folder, _READ_SECONDS)
