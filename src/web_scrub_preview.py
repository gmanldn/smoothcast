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


@dataclass(frozen=True)
class Source:
    session_id: str
    path: Path
    duration: float
    video_stream: int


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

    def __init__(self, start: Callable, *, decoder=decode, clock=time.monotonic):
        self._start = start
        self._decoder = decoder
        self._clock = clock
        self._lock = Lock()
        self._source: Source | None = None
        self._generation = 0
        self._busy = False
        self._retry_at = 0.0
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
            if not allow_decode or self._busy or self._clock() < self._retry_at:
                return fallback
            self._busy = True
            generation = self._generation
        try:
            self._start(lambda: self._finish(source, generation, target))
        except Exception:
            with self._lock:
                self._busy = False
                if generation == self._generation:
                    self._retry_at = self._clock() + FAILURE_BACKOFF
        with self._lock:
            return fallback if generation == self._generation else None

    def _finish(self, source: Source, generation: int, target: float) -> None:
        image = None
        try:
            with self._lock:
                if generation != self._generation:
                    return
            image = self._decoder(source, target)
        except Exception:
            pass  # a preview failure must not affect casting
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
                    else:
                        self._retry_at = self._clock() + FAILURE_BACKOFF
