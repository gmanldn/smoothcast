"""On-demand, generation-bound media reads from one discovered mesh origin.

This is a decoder input primitive, not a cast command or a cache publication.
No peer URL is accepted from a browser, and no complete copy is required.
"""
from __future__ import annotations

from http.client import HTTPException
import re
import threading

import growing_http

from browser_range_source import BrowserRangeSource
from growing_file import Cancelled, Stalled, Superseded
from mesh_file_wire import _CONTENT_RANGE, _valid_resume, parse_wire_uint

GENERATION = re.compile(r"[0-9A-Za-z._-]{1,128}")
PROBE_TIMEOUT = 0.75
READ_TIMEOUT = 5.0
MAX_ORIGINS = 4


class MeshPlaybackSource:
    """One immutable remote generation with the existing bounded block cache."""

    def __init__(self, files, key, origin, url, total, generation):
        self._files, self._key, self._origin, self._url = files, key, origin, url
        self.total, self._generation = total, generation
        self._source = BrowserRangeSource(total, self._fetch)
        self.http_range_window = self._source.http_range_window
        self._relay_lock = threading.Lock()
        self._relay_url = None
        self._closed = False

    def input_url(self):
        """Publish only this verified generation on the existing loopback relay."""
        self._check_origin()
        with self._relay_lock:
            if self._closed:
                raise Cancelled()
            if self._relay_url is None:
                self._relay_url = growing_http.publish(self)
            return self._relay_url

    def cancel(self):
        """Retire the generation, wake readers and revoke its decoder URL."""
        with self._relay_lock:
            self._closed = True
            url, self._relay_url = self._relay_url, None
        self._source.cancel()
        if url is not None:
            growing_http.unpublish(url)

    close = cancel

    def _check_origin(self):
        if self._files.peer_url(self._origin) != self._url:
            self.cancel()
            raise Superseded("Mesh origin is no longer available")

    def read(self, pos, n, *, wait=10.0, stall=30.0):
        self._check_origin()
        return self._source.read(pos, n, wait=wait, stall=stall)

    def _fetch(self, offset, length, timeout):
        self._check_origin()
        end = offset + length - 1
        try:
            conn, reply = self._files._open(
                self._url, self._key, f"bytes={offset}-{end}", False,
                timeout=min(READ_TIMEOUT, timeout))
            try:
                if reply.status == 429 or 500 <= reply.status <= 599:
                    raise Stalled("Mesh peer temporarily busy")
                if not _valid_resume(reply, offset, end, str(self.total), None, self._generation):
                    self.cancel()
                    raise Superseded("Mesh source generation or range changed")
                data = reply.read(length)
                if len(data) != length:
                    raise Stalled("Incomplete mesh block")
                self._check_origin()
                return data
            finally:
                conn.close()
        except (OSError, HTTPException, ValueError) as exc:
            raise Stalled("Mesh block unavailable") from exc


def open_source(files, key):
    """Choose a peer only after a one-byte Range HEAD proves immutable framing."""
    from mesh_files import KEY
    if not isinstance(key, str) or KEY.fullmatch(key) is None:
        return None
    for origin in files.peers_with(key)[:MAX_ORIGINS]:
        url = files.peer_url(origin)
        if not url:
            continue
        try:
            conn, reply = files._open(url, key, "bytes=0-0", True, timeout=PROBE_TIMEOUT)
            try:
                match = _CONTENT_RANGE.fullmatch(reply.getheader("Content-Range") or "")
                total = parse_wire_uint(match.group(3)) if match else None
                generation = reply.getheader("X-SmoothCast-Generation")
                if (total and isinstance(generation, str) and GENERATION.fullmatch(generation)
                        and _valid_resume(reply, 0, 0, str(total), None, generation)
                        and files.peer_url(origin) == url):
                    return MeshPlaybackSource(files, key, origin, url, total, generation)
            finally:
                conn.close()
        except (OSError, HTTPException, ValueError):
            continue
    return None
