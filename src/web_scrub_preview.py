"""Lazy, session-fenced scrub JPEGs for the room remote (#2071).

The control owner alone selects a verified local video. Requests accept only
its opaque session identity and source seconds, never a client path or URL.
Inject the existing bounded lazy-worker admission; no threads or network I/O
are started here. An HTTP integration must still enforce room authorization,
rate limits, and recheck identity before returning an image.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
from pathlib import Path
from threading import Lock
import time
from typing import Callable

MAX_JPEG_BYTES = 256 * 1024
MAX_FRAMES = 48
SLOT_SECONDS = 2.0
NEARBY_SECONDS = 6.0
FAILURE_BACKOFF = 2.0
# Background backfill cadence: one coarse still every five seconds (#2071).
PREFETCH_SECONDS = 5.0
PREFETCH_MAX_FAILURES = 3


@dataclass(frozen=True)
class Source:
    session_id: str
    path: Path
    duration: float
    video_stream: int
    # Opaque content key for the on-disk still index (#423); None = no index.
    key: str | None = None


@dataclass(frozen=True)
class Frame:
    position: float
    jpeg: bytes


def decode(source: Source, position: float) -> bytes:
    """Reuse the existing bounded local-file decoder, on a lazy worker."""
    from screenshot import preview_frame

    return preview_frame(source.path, position, timeout=5,
                         video_stream_index=source.video_stream)


class ScrubPreview:
    """At most one decode in flight, with bounded memory and no request queue."""

    def __init__(self, start: Callable, *, decoder=decode, clock=time.monotonic,
                 still_lookup: Callable | None = None):
        self._start = start
        # (key, position) -> (actual position, JPEG) from the crawled index.
        self._still_lookup = still_lookup
        self._decoder = decoder
        self._clock = clock
        self._lock = Lock()
        self._source: Source | None = None
        self._generation = 0
        self._busy = False
        self._retry_at = 0.0
        self._prefetch = False
        self._prefetch_at = 0.0
        self._prefetch_failures = 0
        self._frames: OrderedDict[float, Frame] = OrderedDict()

    def set_source(self, source: Source | None) -> None:
        """Called by the trusted playback owner; never by a browser request."""
        if source is not None and (
                not source.session_id or not source.path.is_absolute()
                or not math.isfinite(source.duration) or source.duration <= 0
                or type(source.video_stream) is not int or source.video_stream < 0):
            raise ValueError("invalid preview source")
        with self._lock:
            if source != self._source:
                self._source = source
                self._generation += 1
                self._frames.clear()
                self._retry_at = 0.0
                self._prefetch = False
                self._prefetch_at = 0.0
                self._prefetch_failures = 0

    def request(self, session_id: str, position: float, *, exact: bool = False,
                allow_decode: bool = True) -> Frame | None:
        """Return cached image immediately, or None; never wait for decoding.

        A nearby image retains its actual sample timestamp. When settled,
        exact=True requests the position without coarse slot quantisation.
        The caller can set allow_decode=False during playback congestion.
        """
        if (type(position) not in (int, float) or not math.isfinite(position)
                or position < 0):
            return None
        indexed = self._indexed(session_id, position)
        with self._lock:
            source = self._source
            if source is None or session_id != source.session_id or position > source.duration:
                return None
            target = position if exact else math.floor(position / SLOT_SECONDS) * SLOT_SECONDS
            target = min(target, max(0.0, source.duration - 0.05))
            cached = self._frames.get(target)
            if cached is not None:
                self._frames.move_to_end(target)
                return cached
            nearest = min(self._frames, key=lambda t: abs(t - target), default=None)
            fallback = None
            if nearest is not None and abs(nearest - target) <= NEARBY_SECONDS:
                fallback = self._frames[nearest]
                self._frames.move_to_end(nearest)
            if indexed is not None and (fallback is None or not exact
                    or abs(indexed.position - target) < abs(fallback.position - target)):
                fallback = indexed
            if indexed is not None and not exact:
                return indexed          # instant answer from the crawl; no decode
            if not allow_decode or self._busy or self._clock() < self._retry_at:
                return fallback
            self._busy = True
            generation = self._generation
        try:
            self._start(lambda: self._finish(source, generation, target))
        except Exception:  # noqa: BLE001 - rejected admission defers, never breaks the caller
            with self._lock:
                self._busy = False
                if generation == self._generation:
                    self._retry_at = self._clock() + FAILURE_BACKOFF
        with self._lock:
            return fallback if generation == self._generation else None

    def _indexed(self, session_id: str, position: float) -> Frame | None:
        """Nearest still from the on-disk crawl index (never decodes, never raises)."""
        with self._lock:
            source = self._source
            lookup = self._still_lookup
            valid = (lookup is not None and source is not None and source.key
                     and session_id == source.session_id and position <= source.duration)
            key = source.key if valid else None
        if key is None:
            return None
        try:
            hit = lookup(key, position)
        except Exception:  # noqa: BLE001 - an index failure falls back to decoding
            return None
        if (not hit or len(hit) != 2 or not isinstance(hit[1], bytes)
                or not 4 <= len(hit[1]) <= MAX_JPEG_BYTES):
            return None
        return Frame(float(hit[0]), hit[1])

    def prefetch(self, position: float = 0.0) -> None:
        """Backfill coarse stills in the background from ``position`` onwards.

        Called by the trusted owner once a verified seekable source is playing.
        At most one decode is in flight and the walk stops at the source end,
        when the bounded cache is full, after repeated failures, or as soon as
        the source or generation changes. It never blocks and starts no thread
        here: every step uses the injected lazy-worker admission.
        """
        if type(position) not in (int, float) or not math.isfinite(position) or position < 0:
            position = 0.0
        with self._lock:
            source = self._source
            if source is None:
                self._prefetch = False
                return
            self._prefetch = True
            self._prefetch_at = math.floor(position / PREFETCH_SECONDS) * PREFETCH_SECONDS
            self._prefetch_failures = 0
            generation = self._generation
        self._prefetch_step(source, generation)

    def stop_prefetch(self) -> None:
        """Stop the background walk; frames already decoded stay cached."""
        with self._lock:
            self._prefetch = False

    def _prefetch_step(self, source: Source, generation: int) -> None:
        """Schedule one more background slot, if the walk is still valid."""
        with self._lock:
            while True:
                if (not self._prefetch or generation != self._generation
                        or self._source != source or self._busy
                        or len(self._frames) >= MAX_FRAMES):
                    return
                target = self._prefetch_at
                if target >= source.duration:
                    self._prefetch = False
                    return
                if target not in self._frames:
                    break
                self._prefetch_at = target + PREFETCH_SECONDS
            self._busy = True
        try:
            self._start(lambda: self._finish(source, generation, target, prefetch=True))
        except Exception:  # noqa: BLE001 - a rejected admission stops the walk, never the caller
            with self._lock:
                self._busy = False
                self._prefetch = False

    def _finish(self, source: Source, generation: int, target: float, *,
                prefetch: bool = False) -> None:
        image = None
        try:
            with self._lock:
                if generation != self._generation:
                    return
            image = self._decoder(source, target)
        except Exception:  # noqa: BLE001 - a preview decode failure must never affect casting
            import error_log
            error_log.log_throttled("scrub-decode", error_log.site_tag("scrub_preview") + "Scrub still decode failed",
                                    code="runtime.background_job_failed")
        finally:
            with self._lock:
                self._busy = False
                if generation == self._generation:
                    if (isinstance(image, bytes) and 4 <= len(image) <= MAX_JPEG_BYTES
                            and image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9")):
                        self._frames[target] = Frame(target, image)
                        self._frames.move_to_end(target)
                        while len(self._frames) > MAX_FRAMES:
                            self._frames.popitem(last=False)
                        if prefetch:
                            self._prefetch_failures = 0
                            self._prefetch_at = target + PREFETCH_SECONDS
                    else:
                        self._retry_at = self._clock() + FAILURE_BACKOFF
                        if prefetch:
                            self._prefetch_failures += 1
                            if self._prefetch_failures >= PREFETCH_MAX_FAILURES:
                                self._prefetch = False
                            else:
                                self._prefetch_at = target + PREFETCH_SECONDS
                resume = generation == self._generation and self._prefetch
        if resume:
            self._prefetch_step(source, generation)
