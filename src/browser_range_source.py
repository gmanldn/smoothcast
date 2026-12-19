"""Bounded on-demand source for the existing loopback media Range server.

The injected fetch transport must authenticate the selected file/session,
honour the supplied timeout, and return the exact requested byte range.
This module does not own receiver state or initiate browser requests itself.
"""
from __future__ import annotations

from collections import OrderedDict
import threading
import time

from growing_file import Cancelled, Stalled

BLOCK_BYTES = 256 * 1024
CACHE_BYTES = 8 * 1024 * 1024


class BrowserRangeSource:
    """One immutable source identity; coalesce concurrent decoder block reads."""

    def __init__(self, total: int, fetch, *, block_bytes: int = BLOCK_BYTES,
                 cache_bytes: int = CACHE_BYTES) -> None:
        if (type(total) is not int or total <= 0
                or type(block_bytes) is not int or not 0 < block_bytes <= BLOCK_BYTES
                or type(cache_bytes) is not int
                or not block_bytes <= cache_bytes <= CACHE_BYTES):
            raise ValueError("invalid browser range source limits")
        self.total = total
        # The loopback relay must not turn an open-ended decoder Range into a
        # whole-file response. A decoder can explicitly request the next window.
        self.http_range_window = block_bytes
        self._fetch = fetch
        self._block = block_bytes
        self._capacity = cache_bytes // block_bytes
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self._condition = threading.Condition()
        self._fetching = False
        self._cancelled = False

    def cancel(self) -> None:
        """Retire this source permanently; wake readers and discard cached data."""
        with self._condition:
            self._cancelled = True
            self._cache.clear()
            self._condition.notify_all()

    def read(self, pos: int, n: int, *, wait: float = 10.0,
             stall: float = 30.0) -> bytes:
        """Return up to one aligned block; callers continue at the next offset."""
        if type(pos) is not int or pos < 0 or type(n) is not int or n <= 0:
            raise ValueError("invalid browser range read")
        deadline = time.monotonic() + min(wait, stall)
        offset = pos - pos % self._block
        with self._condition:
            while True:
                if self._cancelled:
                    raise Cancelled()
                if pos >= self.total:
                    return b""
                data = self._cache.get(offset)
                if data is not None:
                    self._cache.move_to_end(offset)
                    return data[pos - offset:pos - offset + n]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Stalled()
                if not self._fetching:
                    self._fetching = True
                    break
                self._condition.wait(remaining)

        length = min(self._block, self.total - offset)
        try:
            data = self._fetch(offset, length, remaining)
            if not isinstance(data, bytes) or len(data) != length:
                raise Stalled()
            with self._condition:
                if self._cancelled:
                    raise Cancelled()
                if time.monotonic() >= deadline:
                    raise Stalled()
                self._cache[offset] = data
                self._cache.move_to_end(offset)
                while len(self._cache) > self._capacity:
                    self._cache.popitem(last=False)
                return data[pos - offset:pos - offset + n]
        finally:
            with self._condition:
                self._fetching = False
                self._condition.notify_all()
