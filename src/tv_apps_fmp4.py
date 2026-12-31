"""Cut the fragmented MP4 that FFmpeg writes to a pipe into streaming segments at exact times.

FFmpeg's own segmenters start a segment wherever their clock says, and a run restarted after a seek
drifts from the playlist. Here every frame is read with its time, put into the segment the playlist
promised it to, and written out again, so any run makes the same segment. Pure bytes in, bytes out.
"""
from __future__ import annotations

import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

MAX_BOX = 512 * 1024 * 1024                     # one half-second fragment; more is a broken stream
SYNC, NOT_SYNC = 0x02000000, 0x01010000
_NOT_SYNC_BIT = 0x00010000


class BadStream(ValueError):
    """The bytes are not the MP4 this module asked for."""


@dataclass
class Frame:
    dts: int                                    # in the track's own clock
    pts: int
    data: memoryview
    sync: bool
    length: int                                 # until the next frame, as the encoder guessed


@dataclass
class Stream:
    number: int                                 # track id inside the file
    rate: int                                   # ticks per second
    video: bool
    shift: float = 0.0                          # seconds to take off every time
    frames: list[Frame] = field(default_factory=list)
    segment: int = -1                           # the segment the newest frame went to
    next_dts: int | None = None                 # where the previous segment of this run ended


def boxes(data: bytes | memoryview, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """(type, body start, body end) of each box in a span."""
    while start + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, start)
        head = 8
        if size == 1 and start + 16 <= end:
            size, head = struct.unpack_from(">Q", data, start + 8)[0], 16
        if size < head or start + size > end:
            raise BadStream("box larger than its parent")
        yield kind, start + head, start + size
        start += size


def _find(data: bytes | memoryview, start: int, end: int, *path: bytes) -> tuple[int, int] | None:
    for kind, low, high in boxes(data, start, end):
        if kind == path[0]:
            return (low, high) if len(path) == 1 else _find(data, low, high, *path[1:])
    return None


def tracks(head: bytes) -> list[Stream]:
    """The tracks of an init segment, in file order."""
    found = []
    outer = _find(head, 0, len(head), b"moov")
    for kind, low, high in boxes(head, *outer) if outer else ():
        if kind != b"trak":
            continue
        tkhd, mdhd = _find(head, low, high, b"tkhd"), _find(head, low, high, b"mdia", b"mdhd")
        hdlr = _find(head, low, high, b"mdia", b"hdlr")
        if not (tkhd and mdhd and hdlr):
            raise BadStream("track without a header")
        number = struct.unpack_from(">I", head, tkhd[0] + (20 if head[tkhd[0]] else 12))[0]
        rate = struct.unpack_from(">I", head, mdhd[0] + (20 if head[mdhd[0]] else 12))[0]
        found.append(Stream(number, rate or 1, head[hdlr[0] + 8:hdlr[0] + 12] == b"vide"))
    return found


def _fragment(moof: bytes, offset: int, mdat: memoryview, known: dict[int, Stream]) -> None:
    """Add a fragment's frames to their streams. ``offset`` is where mdat's body starts after moof."""
    for kind, low, high in boxes(moof, 8, len(moof)):
        if kind != b"traf":
            continue
        stream, base, length, size, flags = None, 0, 0, 0, 0
        for part, at, _end in boxes(moof, low, high):
            word = struct.unpack_from(">I", moof, at)[0]
            if part == b"tfhd":
                stream = known.get(struct.unpack_from(">I", moof, at + 4)[0])
                place = at + 8 + (8 if word & 1 else 0) + (4 if word & 2 else 0)
                for bit in (0x8, 0x10, 0x20):
                    if word & bit:
                        value = struct.unpack_from(">I", moof, place)[0]
                        place += 4
                        length, size, flags = ((value, size, flags) if bit == 0x8 else (length, value, flags)
                                               if bit == 0x10 else (length, size, value))
            elif part == b"tfdt":               # signed: a film's first frames can be decoded before zero
                base = struct.unpack_from(">q" if word >> 24 else ">i", moof, at + 4)[0]
            elif part == b"trun" and stream is not None:
                base = _run(moof, at, word, stream, base, (length, size, flags), offset, mdat)


def _run(moof: bytes, at: int, word: int, stream: Stream, dts: int, usual: tuple[int, int, int], offset: int,
         mdat: memoryview) -> int:
    count, place = struct.unpack_from(">I", moof, at + 4)[0], at + 8
    data = 0
    if word & 1:
        data = struct.unpack_from(">i", moof, place)[0] - offset
        place += 4
    first = struct.unpack_from(">I", moof, place)[0] if word & 4 else None
    place += 4 if word & 4 else 0
    for n in range(count):
        length, size, flags = usual
        delay = 0
        if word & 0x100:
            length, place = struct.unpack_from(">I", moof, place)[0], place + 4
        if word & 0x200:
            size, place = struct.unpack_from(">I", moof, place)[0], place + 4
        if word & 0x400:
            flags, place = struct.unpack_from(">I", moof, place)[0], place + 4
        elif n == 0 and first is not None:
            flags = first
        if word & 0x800:
            delay, place = struct.unpack_from(">i", moof, place)[0], place + 4
        if data < 0 or data + size > len(mdat):
            raise BadStream("frame outside its fragment")
        stream.frames.append(Frame(dts, dts + delay, mdat[data:data + size], not flags & _NOT_SYNC_BIT, length))
        data += size
        dts += length
    return dts


def _box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", len(body) + 8, kind) + body


def build(number: int, runs: list[tuple[Stream, int, list[tuple[int, int, bool, memoryview]]]]) -> bytes:
    """One fragment. Each run is (track, first decode time, [(length, pts minus dts, sync, data)])."""
    def moof(offsets: list[int]) -> bytes:
        trafs = []
        for (stream, start, frames), data in zip(runs, offsets):
            rows = b"".join(struct.pack(">IIIi", length, len(body), SYNC if sync else NOT_SYNC, delay)
                            for length, delay, sync, body in frames)
            trafs.append(_box(b"traf", _box(b"tfhd", struct.pack(">II", 0x020000, stream.number)),
                              _box(b"tfdt", struct.pack(">IQ", 1 << 24, start)),
                              _box(b"trun", struct.pack(">IIi", 0x01000F01, len(frames), data), rows)))
        return _box(b"moof", _box(b"mfhd", struct.pack(">II", 0, number)), *trafs)

    sizes = [sum(len(frame[3]) for frame in frames) for _s, _d, frames in runs]
    head = len(moof([0] * len(runs))) + 8
    offsets = [head + sum(sizes[:n]) for n in range(len(runs))]
    if sum(sizes) + 8 > 0xFFFFFFFF:
        raise BadStream("segment too large")
    return b"".join([moof(offsets), struct.pack(">I4s", sum(sizes) + 8, b"mdat"),
                     *(frame[3] for _s, _d, frames in runs for frame in frames)])


def with_delay(head: bytes, delay: float) -> bytes:
    """The same init segment with an edit list that takes *delay* off the time of every picture.

    Pictures are decoded before they are shown, and FFmpeg's reader (so mpv and Kodi) shifts a film
    whose frames say so with a negative offset. So every stored picture is late by one constant instead.
    Never the sound: there the same reader takes an edit list as sound to leave out.
    """
    def track(body: bytes) -> bytes:
        found = tracks(_box(b"moov", _box(b"trak", body)))[0]
        if not found.video:
            return body
        edit = _box(b"edts", _box(b"elst", struct.pack(">IIQqI", 1 << 24, 1, 0, round(delay * found.rate), 0x10000)))
        start, _end = _find(body, 0, len(body), b"tkhd") or (8, 8)
        after = start - 8 + struct.unpack_from(">I", body, start - 8)[0]
        return body[:after] + edit + body[after:]

    whole = []
    for kind, low, high in boxes(head, 0, len(head)):
        body = head[low:high]
        if kind == b"moov":
            body = b"".join(_box(k, track(body[a:b]) if k == b"trak" else body[a:b]) for k, a, b in boxes(body, 0, len(body)))
        whole.append(_box(kind, body))
    return b"".join(whole)


class Cutter:
    """Feed it a pipe's bytes box by box; it hands over whole segments in order.

    ``starts`` are the playlist's segment starts plus the film's end; ``cuts`` are the same times as
    thresholds, a little early, because a container may round a frame's time.
    """

    def __init__(self, starts: list[float], cuts: list[float], first: int, ready: Callable[[int, bytes, bytes], None],
                 *, video_shift: float = 0.0, audio_shift: float = 0.0, delay: float = 0.0, ts_offset: float = 0.0,
                 patience: float = 25.0) -> None:
        """``ready(segment, exact, plain)``: the segment for MP4 players, to be read with ``head``, and the
        same frames with FFmpeg's own decode times plus ``ts_offset``, for the transport stream writer
        after ``plain_head``."""
        self.head = self.plain_head = b""
        self.next = first
        self._starts, self._cuts, self._first, self._ready = starts, cuts, first, ready
        self._shifts = {True: video_shift, False: audio_shift}
        self._delay, self._ts_offset, self._patience = delay, ts_offset, patience
        self._streams: dict[int, Stream] = {}

    @property
    def last(self) -> int:
        return len(self._starts) - 2

    def read(self, source: Callable[[int], bytes], wait: Callable[[int], bool]) -> bool:
        """Until the pipe ends (True) or ``wait(next segment)`` says to stop (False)."""
        head, moof = b"", b""
        while wait(self.next):
            start = _exactly(source, 8)
            if len(start) < 8:
                self._finish()
                return True
            size, kind = struct.unpack(">I4s", start)
            if size == 1:
                more = _exactly(source, 8)
                size, start = struct.unpack(">Q", more)[0] if len(more) == 8 else 0, start + more
            if not len(start) <= size <= MAX_BOX:
                raise BadStream("unexpected box size")
            body = _exactly(source, size - len(start))
            if len(body) < size - len(start):
                self._finish()                  # FFmpeg was stopped mid-write: what came whole still counts
                return True
            if kind in (b"ftyp", b"moov"):
                head += start + body
                if kind == b"moov":
                    self.head, self.plain_head = with_delay(head, self._delay), head
                    for stream in tracks(head):
                        stream.shift, stream.segment = self._shifts[stream.video], self._first - 1
                        self._streams[stream.number] = stream
            elif kind == b"moof":
                moof = start + body
            elif kind == b"mdat" and moof:
                _fragment(moof, len(moof) + len(start), memoryview(body), self._streams)
                moof = b""
                self._cut()
        return False

    def _place(self, frame: Frame, stream: Stream) -> int:
        """The segment a frame belongs to: never earlier than the one before it."""
        when = frame.pts / stream.rate - stream.shift
        at = stream.segment
        limits = self._cuts if stream.video else self._starts
        while at < self.last and when >= limits[at + 1] - (0 if stream.video else 1e-6):
            at += 1
        return at

    def _cut(self) -> None:
        while self.next <= self.last and self._complete(self.next):
            self._emit(self.next, last=False)

    def _reach(self, stream: Stream) -> float:
        return stream.frames[-1].pts / stream.rate - stream.shift if stream.frames else float("-inf")

    def _complete(self, segment: int) -> bool:
        if segment == self.last:
            return False                        # the film's last frames: wait for the pipe to end
        ahead = max(map(self._reach, self._streams.values()), default=float("-inf"))
        # A track with nothing for this long (sound that ended early) must not hold the picture back.
        given_up = ahead > self._starts[segment + 1] + self._patience
        return ahead >= self._starts[segment + 1] and all(
            given_up or self._split(s, segment) is not None for s in self._streams.values())

    def _split(self, stream: Stream, segment: int) -> int | None:
        """How many waiting frames belong to *segment* or before; None while its end is not in sight."""
        keep = stream.segment
        for n, frame in enumerate(stream.frames):
            place = self._place(frame, stream)
            if place > segment:
                stream.segment = keep
                return n
            stream.segment = place
        stream.segment = keep
        return None

    def _emit(self, segment: int, *, last: bool) -> None:
        exact, plain = [], []
        for stream in self._streams.values():
            count = None if last else self._split(stream, segment)
            count = len(stream.frames) if count is None else count
            mine, stream.frames = stream.frames[:count], stream.frames[count:]
            stream.segment = segment
            mine = self._trim(mine, stream, segment)
            if mine:
                rows = self._rows(mine, stream, segment)
                exact.append(rows[0])
                plain.append(rows[1])
        if exact:
            self._ready(segment, build(segment + 1, exact), build(segment + 1, plain))
        self.next = segment + 1                 # only now: others read this as "made up to here"

    def _trim(self, frames: list[Frame], stream: Stream, segment: int) -> list[Frame]:
        """A run starts early to be exact at its first segment: drop what came before that."""
        if segment != self._first:
            return frames
        if stream.video:
            floor = self._cuts[segment] if segment else float("-inf")
            for n, frame in enumerate(frames):
                if frame.sync and frame.pts / stream.rate - stream.shift >= floor:
                    return frames[n:]
            return []
        return [f for f in frames if f.pts / stream.rate - stream.shift >= self._starts[segment] - 1e-6]

    def _rows(self, frames: list[Frame], stream: Stream, segment: int) -> tuple:
        rate, shift = stream.rate, round(stream.shift * stream.rate)
        end = stream.frames[0].dts if stream.frames else frames[-1].dts + frames[-1].length
        steps = [b.dts - a.dts for a, b in zip(frames, frames[1:])] + [max(1, end - frames[-1].dts)]
        plain_start = frames[0].dts - shift + round(self._ts_offset * rate)
        plain = (stream, max(0, plain_start),
                 [(step, f.pts - f.dts, f.sync, f.data) for step, f in zip(steps, frames)])
        if not stream.video:
            return (stream, max(0, frames[0].dts - shift), plain[2]), plain
        # Decoding starts at the segment's start time and lasts exactly as long as the segment, so
        # neighbours made by different runs join without a gap; pictures keep their own times.
        low, high = round(self._starts[segment] * rate), round(self._starts[segment + 1] * rate)
        early = sum(steps[:-1])
        if early >= high - low:
            steps = _even(high - low, len(steps))
        else:
            steps = steps[:-1] + [high - low - early]
        rows, clock = [], low - round(self._delay * rate)      # the edit list takes the delay off again
        for n, (step, frame) in enumerate(zip(steps, frames)):
            shown = frame.pts - shift
            if n == 0 and (segment == 0 or abs(shown - low) < rate // 4):
                shown = low                     # the first picture fills a late start instead of leaving a hole
            rows.append((step, max(0, shown - clock), frame.sync, frame.data))
            clock += step
        return (stream, low, rows), plain

    def _finish(self) -> None:
        """The pipe ended: everything still waiting is the end of the film, or of what could be read."""
        while self.next <= self.last and any(s.frames for s in self._streams.values()):
            whole = [self._split(s, self.next) for s in self._streams.values()]
            self._emit(self.next, last=all(n is None for n in whole))


def _even(total: int, count: int) -> list[int]:
    marks = [total * n // count for n in range(count + 1)]
    return [max(1, b - a) for a, b in zip(marks, marks[1:])]


def _exactly(source: Callable[[int], bytes], count: int) -> bytes:
    parts, left = [], count
    while left > 0:
        part = source(min(left, 1024 * 1024))
        if not part:
            break
        parts.append(part)
        left -= len(part)
    return b"".join(parts)
