"""Whether this room is delivering media to somebody right now (#5600).

The update gate asks before it restarts the single daemon. Kept apart from the
delivery code so the gate can ask without importing FFmpeg or file serving."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import select
import socket
import threading
import time
from typing import Callable, Iterator

from flow_ring import FlowRing
import task_runtime

LINGER_SECONDS = 30.0           # a player that paused, sought or buffered ahead asks again soon
LINGER_MIN_BYTES = 1024 * 1024  # a probe or thumbnail-sized read is not somebody watching
VIEWER_WINDOW = 120.0           # one viewer's small reads add up, and are forgotten, over this long
MAX_VIEWERS = 256               # the least recently active viewer is forgotten first
GONE_EVERY = 0.5                # how often somebody asks whether a viewer hung up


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
    exact. The short linger covers the gap between one player's range requests.

    Only somebody who really read ``LINGER_MIN_BYTES`` lingers: in one delivery, or in
    many small ones from the same address, as mesh playback reads (256 KiB blocks,
    #9323). A viewer's total drains at ``LINGER_MIN_BYTES`` per ``VIEWER_WINDOW``
    (70 kbit/s), so small reads slower than that never hold an update off, and a viewer
    that vanished holds nothing past the linger. The address is only a counting key.
    Reads no file and does no I/O."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._active = 0
        self._until = 0.0
        self._read: OrderedDict[str, tuple[float, float]] = OrderedDict()  # viewer -> (bytes, when)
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
                now = self._clock()
                if max(sent.count, self._viewer_total(peer, sent.count, now)) >= LINGER_MIN_BYTES:
                    self._until = max(self._until, now + LINGER_SECONDS)

    def _viewer_total(self, peer: str | None, count: int, now: float) -> float:
        """With the lock held: what this viewer has read lately, this delivery included."""
        if not peer or not count:
            return 0.0
        total, when = self._read.pop(peer, (0.0, now))
        drained = max(0.0, total - (now - when) * LINGER_MIN_BYTES / VIEWER_WINDOW)
        # Capped, so a long film is forgotten as soon as a short one.
        self._read[peer] = total, _ = min(drained + count, 2.0 * LINGER_MIN_BYTES), now
        if len(self._read) > MAX_VIEWERS:
            self._read.popitem(last=False)
        return total

    def busy(self) -> bool:
        with self._lock:
            return self._active > 0 or self._clock() < self._until

    def reset(self) -> None:
        """Forget the linger (tests, and a room that is being torn down)."""
        with self._lock:
            self._until = 0.0
            self._read.clear()


shared = StreamActivity()


def _gone(connection: socket.socket) -> bool:
    """Has the viewer hung up? A browser sends nothing more after its request (HTTPS: only a goodbye, ValueError)."""
    try:
        readable, _, _ = select.select([connection], [], [], 0)
    except (OSError, ValueError):
        return False                    # cannot be told here (a very high descriptor); writing to it will
    try:
        return bool(readable) and connection.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def when_gone(connection: socket.socket | None, stop: Callable[[], None]) -> task_runtime.Scope:
    """Call *stop* once the viewer has hung up, also while there is nothing to send them; cancel the scope when done.

    It is cancelled already when the viewer went first."""
    scope = task_runtime.shared().scope()

    def watch(_scope: task_runtime.Scope) -> None:
        while connection is not None and not scope.wait(GONE_EVERY):
            if _gone(connection):
                scope.cancel()
                return stop()
    if connection is not None:
        task_runtime.shared().spawn_daemon("media-viewer", scope, watch)
    return scope
