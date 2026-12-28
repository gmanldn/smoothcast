"""Bounded progressive rendition publication contract (#5063).

Pure worker-owned ledger; no file reads or HTTP. Only the trusted segment
publisher may submit evidence after atomic publication and verification of
complete independently decodable fragments. Source authority must be checked
again by every serving request. Millisecond positions are source-relative,
not encoder wall-clock or an estimate of the unprepared tail.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

_DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_SEGMENTS = 16384
MAX_BYTES = 4 * 1024**3
MAX_TIME_MS = 24 * 60 * 60 * 1000
MAX_FRAGMENT_MS = 30000


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


@dataclass(frozen=True)
class Fragment:
    sequence: int
    start_ms: int
    end_ms: int
    size: int
    digest: str


class Publication:
    """Contiguous immutable manifest, bounded by count and cumulative bytes.

    Single owner serializes mutations; snapshots are immutable tuples.
    No guessed duration, missing fragments, unverified tail or stale generation
    may become seekable. No user-provided path or filename is accepted.
    """

    def __init__(self, generation, *, byte_limit=MAX_BYTES, segment_limit=MAX_SEGMENTS,
                 startup_ms=2000):
        if (not _digest(generation) or not _integer(byte_limit, 1, MAX_BYTES)
                or not _integer(segment_limit, 1, MAX_SEGMENTS)
                or not _integer(startup_ms, 1, MAX_FRAGMENT_MS)):
            raise ValueError("invalid progressive publication limits")
        self.generation = generation
        self._byte_limit, self._segment_limit = byte_limit, segment_limit
        self._startup_ms = startup_ms
        self._init = None
        self._segments = []
        self._bytes = 0
        self._end = 0
        self._state = "preparing"

    def _active(self, generation):
        return generation == self.generation and self._state in {"preparing", "ready"}

    def publish_init(self, generation, size, digest):
        if (not self._active(generation) or not _digest(digest)
                or not _integer(size, 1, self._byte_limit)):
            return False
        if self._init is not None:
            return self._init == (size, digest)
        self._init = (size, digest)
        self._bytes = size
        return True

    def publish(self, generation, fragment):
        if (not self._active(generation) or self._init is None
                or not isinstance(fragment, Fragment)
                or not _integer(fragment.sequence, 0, self._segment_limit - 1)
                or not _integer(fragment.start_ms, 0, MAX_TIME_MS - 1)
                or not _integer(fragment.end_ms, 1, MAX_TIME_MS)
                or not 0 < fragment.end_ms - fragment.start_ms <= MAX_FRAGMENT_MS
                or not _integer(fragment.size, 1, self._byte_limit)
                or not _digest(fragment.digest)):
            return False
        if fragment.sequence < len(self._segments):
            return self._segments[fragment.sequence] == fragment
        if (fragment.sequence != len(self._segments) or fragment.start_ms != self._end
                or self._bytes + fragment.size > self._byte_limit):
            return False
        self._segments.append(fragment)
        self._bytes += fragment.size
        self._end = fragment.end_ms
        if self._end >= self._startup_ms:
            self._state = "ready"
        return True

    def finish(self, generation, duration_ms):
        """Only a successful worker with verified complete output may finish."""
        if (not self._active(generation) or not self._segments
                or not _integer(duration_ms, 1, MAX_TIME_MS) or duration_ms != self._end):
            return False
        self._state = "complete"
        return True

    def cancel(self):
        self._state = "cancelled"
        self._init = None
        self._segments.clear()
        self._bytes = self._end = 0

    def snapshot(self, generation):
        """Return immutable evidence for a freshly authorised source generation."""
        if generation != self.generation or self._state == "cancelled":
            return None
        return {"state": self._state, "init": self._init,
                "segments": tuple(self._segments), "buffered_ms": self._end,
                "duration_ms": self._end if self._state == "complete" else None,
                "bytes": self._bytes}

    def seekable(self, generation, position_ms):
        if generation != self.generation or self._state not in {"ready", "complete"}:
            return False
        return _integer(position_ms, 0, self._end - 1)


def playlist(snapshot, generation):
    """Render an fMP4 HLS media playlist from an authorised snapshot.

    Lists only verified published fragments, so the playable range is exactly
    the buffered range; ENDLIST (a final duration) appears only once complete.
    ``generation`` is the server-computed 64-hex source generation. URIs are
    query-only references (``?preview=1&generation=..&progressive=<name>``) that
    resolve against the playlist URL to the authenticated query route; they
    carry fixed names and sequence numbers only, never paths.
    Returns None when nothing is servable.
    """
    if (not snapshot or snapshot["state"] not in {"ready", "complete"}
            or snapshot["init"] is None or not snapshot["segments"]
            or not isinstance(generation, str)
            or re.fullmatch(r"[0-9a-f]{64}", generation) is None):
        return None
    def uri(name):
        return f"?preview=1&generation={generation}&progressive={name}"

    segs = snapshot["segments"]
    target = max(-(-(s.end_ms - s.start_ms) // 1000) for s in segs)
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{target}",
             "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:" + ("VOD" if snapshot["state"] == "complete" else "EVENT"),
             "#EXT-X-INDEPENDENT-SEGMENTS", f'#EXT-X-MAP:URI="{uri("init.mp4")}"']
    for s in segs:
        lines += [f"#EXTINF:{(s.end_ms - s.start_ms) / 1000:.3f},", uri(f"{s.sequence}.m4s")]
    if snapshot["state"] == "complete":
        lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


_SEGMENT_NAME = re.compile(r"(0|[1-9][0-9]{0,4})\.m4s")


def resolve(snapshot, name):
    """Map a requested name to published evidence, or None.

    Accepts exactly ``init.mp4`` or ``<sequence>.m4s`` (canonical decimal, no
    separators or encodings). Returns ``(kind, size, digest, start_ms, end_ms)``
    only for entries in a freshly authorised snapshot; init has no time range.
    """
    if not snapshot or snapshot.get("state") not in {"preparing", "ready", "complete"}:
        return None
    if not isinstance(name, str):
        return None
    if name == "init.mp4":
        init = snapshot["init"]
        return None if init is None else ("init", init[0], init[1], None, None)
    match = _SEGMENT_NAME.fullmatch(name)
    if match is None:
        return None
    sequence = int(match.group(1))
    segs = snapshot["segments"]
    if sequence >= len(segs):
        return None
    s = segs[sequence]
    return ("segment", s.size, s.digest, s.start_ms, s.end_ms)


def status(snapshot):
    """Public progress only: no paths, digests, sizes or generation."""
    if not snapshot or snapshot.get("state") not in {"preparing", "ready", "complete"}:
        return None
    return {"state": snapshot["state"], "buffered_ms": snapshot["buffered_ms"],
            "duration_ms": snapshot["duration_ms"]}
