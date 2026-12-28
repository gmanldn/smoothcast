"""Whether this room is delivering media to somebody right now (#5600).

The update gate asks before it restarts the single daemon. Kept apart from the
delivery code so the gate can ask without importing FFmpeg or file serving."""
from __future__ import annotations

from contextlib import contextmanager
import threading
import time
from typing import Callable, Iterator

from flow_ring import FlowRing

LINGER_SECONDS = 30.0           # a player that paused, sought or buffered ahead asks again soon
LINGER_MIN_BYTES = 1024 * 1024  # a probe or thumbnail-sized read is not somebody watching


class Sent:
    """Bytes one delivery has written; only a real stream outlives its own request."""

    def __init__(self, flows: FlowRing | None = None, peer: str | None = None, kind: str = "media",
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.count = 0
        self._flows, self._peer, self._kind, self._clock = flows, peer, kind, clock

    def add(self, count: int) -> None:
        count = max(0, int(count))
        self.count += count
        if self._flows is not None and self._peer:
            self._flows.record(self._peer, self._kind, "data", count, now=self._clock())


class CountedWriter:
    """A response body writer that reports what really went down the wire."""

    def __init__(self, wfile, sent: Sent) -> None:
        self._wfile, self._sent = wfile, sent

    def write(self, chunk):
        written = self._wfile.write(chunk)
        self._sent.add(len(chunk))
        return written

    def __getattr__(self, name: str):
        return getattr(self._wfile, name)


class StreamActivity:
    """Whether a media body is being delivered now, or was until a moment ago (#5600).

    A restart for an update cuts every open stream: a guest watching in the browser,
    a room screen, a mesh peer playing or copying a file from this node. In flight is
    exact. The short linger covers the gap between one player's range requests. A
    delivery under ``LINGER_MIN_BYTES`` never lingers, so periodic small reads cannot
    hold an update off for ever. Reads no file and does no I/O."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._active = 0
        self._until = 0.0
        self.flows = FlowRing()

    @contextmanager
    def serving(self, peer: str | None = None, kind: str = "media") -> Iterator[Sent]:
        """Count one delivery; with ``peer`` also leave open/data/close metadata in the flow ring."""
        sent = Sent(self.flows if peer else None, peer, kind, self._clock)
        if peer:
            self.flows.record(peer, kind, "open", now=self._clock())
        with self._lock:
            self._active += 1
        try:
            yield sent
        finally:
            if peer:
                self.flows.record(peer, kind, "close", now=self._clock())
            with self._lock:
                self._active -= 1
                if sent.count >= LINGER_MIN_BYTES:
                    self._until = max(self._until, self._clock() + LINGER_SECONDS)

    def busy(self) -> bool:
        with self._lock:
            return self._active > 0 or self._clock() < self._until

    def reset(self) -> None:
        """Forget the linger (tests, and a room that is being torn down)."""
        with self._lock:
            self._until = 0.0


shared = StreamActivity()
