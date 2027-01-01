"""On-demand, generation-bound media reads from one discovered mesh origin.

This is a decoder input primitive, not a cast command or a cache publication.
No peer URL is accepted from a browser, and no complete copy is required.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from http.client import HTTPException, HTTPResponse
import re
import threading
import time

import growing_http

from browser_range_source import BrowserRangeSource
from growing_file import Cancelled, Stalled, Superseded
from mesh_file_wire import KEY, _CONTENT_RANGE, _valid_resume, parse_wire_uint

GENERATION = re.compile(r"[0-9A-Za-z._-]{1,128}")
PROBE_TIMEOUT = 0.75
READ_TIMEOUT = 5.0
MAX_ORIGINS = 4
STALLS_BEFORE_FAILOVER = 3
# A holder that refuses fails in milliseconds; one that went silent costs a whole
# timeout every read. Count that waiting too, so silence is settled inside the 10 s
# crash budget of data/mesh_basics.yml instead of after three full timeouts (#8065).
# The other 4 s cover the film already in hand, the decoder's reconnect and the message.
# A read already waiting is not cut short for failover: the first silent one still runs
# its READ_TIMEOUT, then another copy is tried at once.
SILENCE_BEFORE_FAILOVER = 2.0
SILENCE_BEFORE_LOSS = 6.0


class MeshPlaybackSource:
    """One immutable remote object with the existing bounded block cache.

    The origin may change mid-stream, but only to a peer that serves the same
    size and byte-identical witness blocks. Peer generations come from each
    peer's own file stat, so they can never prove two copies equal.
    """

    # Marker read by streamer via getattr, so the cast agent never imports this module.
    is_mesh_source = True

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
        self._silence = 0.0  # seconds spent on failed block reads since a block last arrived
        # FFmpeg exits 0 after an input error, so a lost holder would look like the
        # film's normal end (#9319). The owner of the LOAD is told here instead.
        self.on_lost = None      # callable(plain sentence), called at most once
        self.holder_name = None  # callable(origin id) -> the computer's name
        self._misses = 0         # failed reads since a block last arrived

    def input_url(self):
        """Publish only this verified object on the existing loopback relay."""
        self._check_origin(time.monotonic() + 10.0)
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
        try:
            self._source.cancel()
        finally:
            if url is not None:
                growing_http.unpublish(url)

    close = cancel

    def _remaining(self, deadline):
        if self._closed:
            raise Cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Stalled("Mesh read deadline exhausted")
        return remaining

    @contextmanager
    def _transition(self, deadline):
        if not self._transition_lock.acquire(timeout=self._remaining(deadline)):
            self._remaining(deadline)
            raise Stalled("Mesh transition is busy")
        try:
            self._remaining(deadline)
            yield
        finally:
            self._transition_lock.release()

    def _check_origin(self, deadline):
        self._remaining(deadline)
        with self._origin_lock:
            origin, url = self._origin, self._url
        if self._files.peer_url(origin) == url:
            return
        with self._transition(deadline):
            # A preceding reader may already have repaired the origin.
            with self._origin_lock:
                origin, url = self._origin, self._url
            if self._files.peer_url(origin) == url:
                return
            if not self._fail_over(deadline, lost=url):
                self._remaining(deadline)
                self.cancel()
                raise Superseded("Mesh origin is no longer available")

    def read(self, pos, n, *, wait=10.0, stall=30.0):
        deadline = time.monotonic() + min(wait, stall)
        try:
            self._check_origin(deadline)
            remaining = self._remaining(deadline)
            return self._source.read(pos, n, wait=remaining, stall=remaining)
        except (Stalled, Superseded) as exc:
            self._misses += 1
            # The decoder gives up after as many failed reads as failover needs.
            if (isinstance(exc, Superseded) or self._misses >= STALLS_BEFORE_FAILOVER
                    or self._silence >= SILENCE_BEFORE_LOSS):
                self._report_lost()
            raise

    def _report_lost(self):
        notify, self.on_lost = self.on_lost, None
        if notify is None:
            return
        with self._origin_lock:
            origin = self._origin
        name = self.holder_name(origin) if self.holder_name is not None else ""
        notify(f"{name or 'The other computer'} stopped answering, so playback ended. "
               "Check that it is on and connected, then try again.")

    def _get(self, url, generation, offset, length, timeout, *, patience=READ_TIMEOUT,
             spare=None):
        """One framed block from `url`; Stalled when busy, Superseded when it changed.

        `timeout` bounds the whole body; `patience` bounds one wait with no byte at all.
        `spare` says whether another copy is listed: then half the time is kept for it.
        """
        end = offset + length - 1
        started = time.monotonic()
        try:
            conn, reply = self._files._open(
                url, self._key, f"bytes={offset}-{end}", False,
                timeout=min(patience, timeout))
            try:
                if reply.status == 429 or 500 <= reply.status <= 599:
                    raise Stalled("Mesh peer temporarily busy")
                if not _valid_resume(reply, offset, end, str(self.total), None, generation):
                    raise Superseded("Mesh source generation or range changed")
                data = _read_body(reply, length, started, timeout, spare)
                if len(data) != length:
                    raise Stalled("Incomplete mesh block")
                return data
            finally:
                conn.close()
        except (OSError, HTTPException, ValueError) as exc:
            raise Stalled("Mesh block unavailable") from exc

    def _fetch(self, offset, length, timeout):
        deadline = time.monotonic() + timeout
        with self._transition(deadline):
            return self._fetch_current(offset, length, deadline)

    def _fetch_current(self, offset, length, deadline):
        self._check_origin(deadline)
        with self._origin_lock:
            url, generation = self._url, self._generation
        started = time.monotonic()
        remaining = self._remaining(deadline)
        try:
            # Never wait past the moment this silence counts as a loss.
            patience = max(PROBE_TIMEOUT, SILENCE_BEFORE_LOSS - self._silence)
            data = self._get(url, generation, offset, length, remaining,
                             patience=min(READ_TIMEOUT, patience), spare=self._has_spare)
        except Superseded:
            if not self._fail_over(deadline, lost=url):
                self._remaining(deadline)
                self.cancel()
                raise
            with self._origin_lock:
                url, generation = self._url, self._generation
            data = self._get(url, generation, offset, length, self._remaining(deadline))
        except Stalled:
            self._stalls += 1
            self._silence += time.monotonic() - started
            if (self._stalls < STALLS_BEFORE_FAILOVER
                    and self._silence < SILENCE_BEFORE_FAILOVER):
                raise
            self._stalls = 0
            if not self._fail_over(deadline, lost=url):
                raise
            self._silence = 0.0
            # A verified replacement is ready: finish this read rather than
            # forcing the decoder to reconnect. Keep the original read budget.
            with self._origin_lock:
                url, generation = self._url, self._generation
            data = self._get(url, generation, offset, length, self._remaining(deadline))
        self._stalls = self._misses = 0
        self._silence = 0.0
        # A peer can disappear during GET. Include this completed block in the
        # witness before any transition, so the replacement must match it too.
        self._remember(offset, data)
        self._check_origin(deadline)
        self._remaining(deadline)
        return data

    def _has_spare(self):
        with self._origin_lock:
            current = self._origin
        return any(origin != current and self._files.peer_url(origin)
                   for origin in self._files.peers_with(self._key)[:MAX_ORIGINS])

    def _remember(self, offset, data):
        digest = hashlib.sha256(data).digest()
        with self._origin_lock:
            first = min(self._witness, default=offset)
            self._witness = {first: self._witness.get(first, (len(data), digest)),
                             offset: (len(data), digest)}

    def _fail_over(self, deadline, lost=None):
        """Adopt another peer only if its size and every witness block match."""
        with self._origin_lock:
            witness = dict(self._witness)
        for origin in self._files.peers_with(self._key)[:MAX_ORIGINS]:
            self._remaining(deadline)
            url = self._files.peer_url(origin)
            if not url or url == lost or self._closed:
                continue
            found = _probe(self._files, self._key, origin,
                           timeout=min(PROBE_TIMEOUT, self._remaining(deadline)))
            if found is None or found[1] != self.total:
                continue
            candidate_url, _, generation = found
            if (candidate_url != url or candidate_url == lost
                    or self._files.peer_url(origin) != candidate_url or self._closed):
                continue
            try:
                for offset, (length, digest) in sorted(witness.items()):
                    data = self._get(candidate_url, generation, offset, length,
                                     min(PROBE_TIMEOUT * 4, self._remaining(deadline)))
                    if hashlib.sha256(data).digest() != digest:
                        raise Superseded("Mesh replacement peer has different bytes")
            except (Stalled, Superseded):
                continue
            self._remaining(deadline)
            # The endpoint can remain live after its catalogue withdraws this
            # object. Recheck membership outside the relay/cache locks.
            if origin not in self._files.peers_with(self._key):
                continue
            with self._relay_lock:
                self._remaining(deadline)
                if self._files.peer_url(origin) != candidate_url:
                    continue
                with self._origin_lock:
                    self._origin, self._url, self._generation = origin, candidate_url, generation
                return True
        self._remaining(deadline)
        return False


def _read_body(reply, length, started, timeout, spare):
    """Up to `length` bytes, given up in time however steadily they drip in."""
    if not isinstance(reply, HTTPResponse):
        return reply.read(length)
    parts, missing = [], length
    while missing:
        part = reply.read1(missing)
        if not part:
            break
        parts.append(part)
        missing -= len(part)
        spent = time.monotonic() - started
        if missing and spent >= timeout / 2:
            if spent >= timeout or (spare is not None and spare()):
                raise Stalled("Mesh block arrived too slowly")
            spare = None  # asked once: this copy is the only one, so let it finish
    return b"".join(parts)


def _probe(files, key, origin, *, timeout=PROBE_TIMEOUT):
    """(url, total, generation) when a one-byte Range HEAD proves immutable framing."""
    url = files.peer_url(origin)
    if not url:
        return None
    try:
        conn, reply = files._open(url, key, "bytes=0-0", True, timeout=timeout)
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
