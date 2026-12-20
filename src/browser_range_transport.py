"""Owner-bound request/reply transport for browser-backed decoder reads.

The portal authenticates the owner at each request. Each registered source
represents one selected file and generation; do not rebind it to a new file.
No receiver control, filesystem paths, or unbounded queues belong here.
"""
from __future__ import annotations

from dataclasses import dataclass
import hmac
import secrets
import threading
import time

import growing_http

from browser_range_source import BLOCK_BYTES, BrowserRangeSource
from growing_file import Cancelled, Stalled

MAX_SOURCES = 8
MAX_WAIT = 20.0
SERVING_WINDOW = 2.0  # the browser polls every 125 ms while it serves a source
FIRST_POLL_GRACE = 2.0  # the page starts polling when its chunk receipt arrives


@dataclass
class _Request:
    id: str
    offset: int
    length: int
    deadline: float
    data: bytes | None = None


class RangeSession:
    """One source generation and at most one outstanding decoder fetch."""

    def __init__(self, owner_key: str, total: int) -> None:
        self.id = secrets.token_urlsafe(24)
        self.owner_key = owner_key
        self.total = total
        self._condition = threading.Condition()
        self._pending: _Request | None = None
        self._closed = False
        self._input_url: str | None = None
        self._last_poll = 0.0
        self._created = time.monotonic()
        self.source = BrowserRangeSource(total, self.fetch)

    def serving(self, within: float = SERVING_WINDOW) -> bool:
        """Whether the owner's browser polled recently enough to answer a fetch.

        A new session gets a short bounded grace for the page's first poll, so a
        decoder that probes before the receipt reaches the page is not refused.
        """
        with self._condition:
            deadline = self._created + FIRST_POLL_GRACE
            while not self._closed and not self._last_poll:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return not self._closed and time.monotonic() - self._last_poll <= within

    def is_serving(self, within: float = SERVING_WINDOW) -> bool:
        """Nonblocking heartbeat check for mesh/RPC callbacks."""
        with self._condition:
            return not self._closed and bool(self._last_poll) and time.monotonic() - self._last_poll <= within

    def read(self, pos: int, n: int, *, wait: float = 10.0, stall: float = 30.0) -> bytes:
        """``PartialFile.index`` adapter: one browser-served block at *pos*."""
        return self.source.read(pos, n, wait=wait, stall=stall)

    def input_url(self) -> str:
        """Return a stable, loopback-only decoder URL for this generation."""
        with self._condition:
            if self._closed:
                raise Cancelled()
            if self._input_url is None:
                self._input_url = growing_http.publish(self.source)
            return self._input_url

    def owns(self, owner_key: str) -> bool:
        # compare_digest raises TypeError for non-ASCII str; an attacker-supplied
        # key must be a plain mismatch, never a 500 (compare as UTF-8 bytes).
        if not isinstance(owner_key, str):
            return False
        return hmac.compare_digest(self.owner_key.encode("utf-8"),
                                   owner_key.encode("utf-8", "surrogatepass"))

    def fetch(self, offset: int, length: int, timeout: float) -> bytes:
        if (type(offset) is not int or type(length) is not int or offset < 0
                or not 0 < length <= BLOCK_BYTES or offset + length > self.total):
            raise ValueError("invalid decoder range")
        deadline = time.monotonic() + min(MAX_WAIT, timeout)
        request = _Request(secrets.token_urlsafe(24), offset, length, deadline)
        with self._condition:
            if self._closed:
                raise Cancelled()
            if self._pending is not None:
                raise Stalled()
            self._pending = request
            self._condition.notify_all()
            try:
                while True:
                    if self._closed:
                        raise Cancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise Stalled()
                    if request.data is not None:
                        return request.data
                    self._condition.wait(remaining)
            finally:
                self._pending = None
                self._condition.notify_all()

    def poll(self, owner_key: str) -> dict | None:
        """Return an outstanding range only to the authenticated source owner."""
        if not self.owns(owner_key):
            raise PermissionError("unknown source")
        with self._condition:
            if self._closed:
                raise Cancelled()
            if not self._last_poll:
                self._condition.notify_all()
            self._last_poll = time.monotonic()
            request = self._pending
            if (request is None or request.data is not None
                    or time.monotonic() >= request.deadline):
                return None
            return {"id": request.id, "offset": request.offset, "length": request.length}

    def reply(self, owner_key: str, request_id: str, data: bytes) -> bool:
        """Accept one exact reply; late, duplicate, or wrong-generation data fails."""
        if not self.owns(owner_key):
            raise PermissionError("unknown source")
        with self._condition:
            request = self._pending
            if (self._closed or request is None or request.id != request_id
                    or request.data is not None or time.monotonic() >= request.deadline
                    or type(data) is not bytes or len(data) != request.length):
                return False
            request.data = data
            self._condition.notify_all()
            return True

    def close(self) -> None:
        with self._condition:
            self._closed = True
            url, self._input_url = self._input_url, None
            self._condition.notify_all()
        self.source.cancel()
        if url is not None:
            growing_http.unpublish(url)


class RangeRegistry:
    """Bound the number of live sources; trusted route planner creates sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, RangeSession] = {}
        self._closed = False

    def create(self, owner_key: str, total: int) -> RangeSession:
        if (not isinstance(owner_key, str) or len(owner_key) != 64
                or any(c not in "0123456789abcdef" for c in owner_key)):
            raise ValueError("invalid source owner")
        with self._lock:
            if self._closed or len(self._sessions) >= MAX_SOURCES:
                raise Stalled()
            session = RangeSession(owner_key, total)
            self._sessions[session.id] = session
            return session

    def get(self, owner_key: str, source_id: str) -> RangeSession | None:
        with self._lock:
            session = self._sessions.get(source_id)
            return session if session is not None and session.owns(owner_key) else None

    def remove(self, source_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(source_id, None)
        if session is not None:
            session.close()

    def retain_owner_keys(self, active) -> None:
        # Run the caller's predicate outside the lock (it may re-enter the
        # registry) and close every retired session even if it raises midway.
        with self._lock:
            snapshot = tuple(self._sessions.items())
        expired = []
        error = None
        for key, session in snapshot:
            try:
                keep = active(session.owner_key)
            except Exception as exc:  # noqa: BLE001 - fail closed: unknown liveness is retired
                error = error or exc
                keep = False
            if not keep:
                expired.append((key, session))
        retired = []
        with self._lock:
            for key, session in expired:
                if self._sessions.get(key) is session:
                    retired.append(self._sessions.pop(key))
        for session in retired:
            session.close()
        if error is not None:
            raise error

    def close(self) -> None:
        with self._lock:
            self._closed = True
            sessions = tuple(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()
