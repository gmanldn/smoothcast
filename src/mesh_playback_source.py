"""On-demand, generation-bound media reads from one discovered mesh origin.

This is a decoder input primitive, not a cast command or a cache publication.
No peer URL is accepted from a browser, and no complete copy is required.
"""
from __future__ import annotations

import hashlib
from http.client import HTTPException
import re
import threading

import growing_http

from browser_range_source import BrowserRangeSource
from growing_file import Cancelled, Stalled, Superseded
from mesh_file_wire import KEY, _CONTENT_RANGE, _valid_resume, parse_wire_uint

GENERATION = re.compile(r"[0-9A-Za-z._-]{1,128}")
PROBE_TIMEOUT = 0.75
READ_TIMEOUT = 5.0
MAX_ORIGINS = 4
STALLS_BEFORE_FAILOVER = 3


class MeshPlaybackSource:
    """One immutable remote object with the existing bounded block cache.

    The origin may change mid-stream, but only to a peer that serves the same
    size and byte-identical witness blocks. Peer generations come from each
    peer's own file stat, so they can never prove two copies equal.
    """

    def __init__(self, files, key, origin, url, total, generation):
        self._files, self._key, self._origin, self._url = files, key, origin, url
        self.total, self._generation = total, generation
        self._source = BrowserRangeSource(total, self._fetch)
        self.http_range_window = self._source.http_range_window
        self._relay_lock = threading.Lock()
        self._origin_lock = threading.Lock()
        # A single transition lane also covers in-flight block validation. Do
        # not hold the relay/cache locks across peer I/O; cancellation stays live.
        self._transition_lock = threading.RLock()
        self._relay_url = None
        self._closed = False
        self._witness = {}  # offset -> (length, digest): first and latest block read
        self._stalls = 0

    def input_url(self):
        """Publish only this verified object on the existing loopback relay."""
        self._check_origin()
        with self._relay_lock:
            if self._closed:
                raise Cancelled()
            if self._relay_url is None:
                self._relay_url = growing_http.publish(self)
            return self._relay_url

    def cancel(self):
        """Retire the source, wake readers and revoke its decoder URL."""
        with self._relay_lock:
            self._closed = True
            url, self._relay_url = self._relay_url, None
        self._source.cancel()
        if url is not None:
            growing_http.unpublish(url)

    close = cancel

    def _check_origin(self):
        if self._closed:
            raise Cancelled()
        with self._origin_lock:
            origin, url = self._origin, self._url
        if self._files.peer_url(origin) == url:
            return
        with self._transition_lock:
            if self._closed:
                raise Cancelled()
            # A preceding reader may already have repaired the origin.
            with self._origin_lock:
                origin, url = self._origin, self._url
            if self._files.peer_url(origin) == url:
                return
            if not self._fail_over(lost=url):
                if self._closed:
                    raise Cancelled()
                self.cancel()
                raise Superseded("Mesh origin is no longer available")

    def read(self, pos, n, *, wait=10.0, stall=30.0):
        self._check_origin()
        return self._source.read(pos, n, wait=wait, stall=stall)

    def _get(self, url, generation, offset, length, timeout):
        """One framed block from `url`; Stalled when busy, Superseded when it changed."""
        end = offset + length - 1
        try:
            conn, reply = self._files._open(
                url, self._key, f"bytes={offset}-{end}", False,
                timeout=min(READ_TIMEOUT, timeout))
            try:
                if reply.status == 429 or 500 <= reply.status <= 599:
                    raise Stalled("Mesh peer temporarily busy")
                if not _valid_resume(reply, offset, end, str(self.total), None, generation):
                    raise Superseded("Mesh source generation or range changed")
                data = reply.read(length)
                if len(data) != length:
                    raise Stalled("Incomplete mesh block")
                return data
            finally:
                conn.close()
        except (OSError, HTTPException, ValueError) as exc:
            raise Stalled("Mesh block unavailable") from exc

    def _fetch(self, offset, length, timeout):
        with self._transition_lock:
            return self._fetch_current(offset, length, timeout)

    def _fetch_current(self, offset, length, timeout):
        self._check_origin()
        with self._origin_lock:
            url, generation = self._url, self._generation
        try:
            data = self._get(url, generation, offset, length, timeout)
        except Superseded:
            if not self._fail_over(lost=url):
                if self._closed:
                    raise Cancelled()
                self.cancel()
                raise
            with self._origin_lock:
                url, generation = self._url, self._generation
            data = self._get(url, generation, offset, length, timeout)
        except Stalled:
            self._stalls += 1
            if self._stalls >= STALLS_BEFORE_FAILOVER:
                self._stalls = 0
                self._fail_over(lost=url)
            raise
        self._stalls = 0
        # A peer can disappear during GET. Include this completed block in the
        # witness before any transition, so the replacement must match it too.
        self._remember(offset, data)
        self._check_origin()
        if self._closed:
            raise Cancelled()
        return data

    def _remember(self, offset, data):
        digest = hashlib.sha256(data).digest()
        with self._origin_lock:
            first = min(self._witness, default=offset)
            self._witness = {first: self._witness.get(first, (len(data), digest)),
                             offset: (len(data), digest)}

    def _fail_over(self, lost=None):
        """Adopt another peer only if its size and every witness block match."""
        with self._origin_lock:
            witness = dict(self._witness)
        for origin in self._files.peers_with(self._key)[:MAX_ORIGINS]:
            url = self._files.peer_url(origin)
            if not url or url == lost or self._closed:
                continue
            found = _probe(self._files, self._key, origin)
            if found is None or found[1] != self.total:
                continue
            candidate_url, _, generation = found
            if (candidate_url != url or candidate_url == lost
                    or self._files.peer_url(origin) != candidate_url or self._closed):
                continue
            try:
                for offset, (length, digest) in sorted(witness.items()):
                    data = self._get(candidate_url, generation, offset, length, PROBE_TIMEOUT * 4)
                    if hashlib.sha256(data).digest() != digest:
                        raise Superseded("Mesh replacement peer has different bytes")
            except (Stalled, Superseded):
                continue
            with self._relay_lock:
                if self._closed or self._files.peer_url(origin) != candidate_url:
                    continue
                with self._origin_lock:
                    self._origin, self._url, self._generation = origin, candidate_url, generation
                return True
        return False


def _probe(files, key, origin):
    """(url, total, generation) when a one-byte Range HEAD proves immutable framing."""
    url = files.peer_url(origin)
    if not url:
        return None
    try:
        conn, reply = files._open(url, key, "bytes=0-0", True, timeout=PROBE_TIMEOUT)
        try:
            match = _CONTENT_RANGE.fullmatch(reply.getheader("Content-Range") or "")
            total = parse_wire_uint(match.group(3)) if match else None
            generation = reply.getheader("X-SmoothCast-Generation")
            if (total and isinstance(generation, str) and GENERATION.fullmatch(generation)
                    and _valid_resume(reply, 0, 0, str(total), None, generation)
                    and files.peer_url(origin) == url):
                return url, total, generation
        finally:
            conn.close()
    except (OSError, HTTPException, ValueError):
        pass
    return None


def open_source(files, key):
    """Choose a peer only after a one-byte Range HEAD proves immutable framing."""
    if not isinstance(key, str) or KEY.fullmatch(key) is None:
        return None
    for origin in files.peers_with(key)[:MAX_ORIGINS]:
        found = _probe(files, key, origin)
        if found is not None:
            url, total, generation = found
            return MeshPlaybackSource(files, key, origin, url, total, generation)
    return None
