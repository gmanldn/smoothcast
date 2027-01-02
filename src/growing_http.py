"""Loopback Range server for a still-arriving upload (#768).

ffmpeg reads ``http://127.0.0.1:<port>/<token>`` instead of the partial file, so
a slow or paused upload makes the read *wait* (``Growing.read``) instead of
hitting EOF and ending the stream. Seeks work (Range). Loopback only; the token
is random, per source, and never sent to the browser.
"""
from __future__ import annotations

from collections import deque
from http.server import BaseHTTPRequestHandler
import re
import secrets
import selectors
import socket
import threading
import time

from growing_file import Cancelled, Stalled, Superseded
from http_listener import ThreadingHTTPServer
import task_runtime

_RANGE = re.compile(r"bytes=(\d{0,15})-(\d{0,15})\Z")
CHUNK = 1024 * 1024
# The send wait bounds a reader that stopped, not one that is merely slow
# (low-bitrate media under ``-readrate``), so every accepted byte restarts it
# (#3042). A socket timeout cannot express that: it waits for the socket to be
# *writable*, which Linux reports only once about a third of the send buffer is
# free, so a steady reader below that rate looked stopped (#9916).
SEND_BUFFER = 128 * 1024
# Windows accepts a whole buffer in one ``send`` and refuses the next until the
# backlog is under SEND_BUFFER again, so progress is only seen a slice at a time:
# the slowest reader kept is about SEND_SLICE per read wait (#9887, #9954).
SEND_SLICE = 16 * 1024
SEND_RETRY_SECONDS = 0.05  # retry a full buffer even while not yet "writable"
READ_WAIT_SECONDS = 20.0
# With both buffers full the kernel accepts nothing more until the reader has
# taken a large block: about 110 KB on Linux, over 245 KB on macOS. FFmpeg at
# playback speed needs 27 s for that at 32 kbit/s, so the read wait cut quiet
# films and speech short. A reader that exits resets its socket and is dropped
# at once; this only bounds one that stays connected without reading (#9797).
SEND_WAIT_SECONDS = 300.0
MAX_READERS = 8
# A sequential upload cannot deliver bytes this far past its frontier within
# one read wait. Container probes (Matroska Tags/Cues near EOF) land here. When
# the uploading browser serves ranges on demand (``PartialFile.index``), those
# blocks are fetched from it directly so the demuxer gets its index, duration
# and seek table at once; otherwise the read fails immediately so the demuxer
# continues without the tail instead of stalling past the watchdog (#2303).
FAR_AHEAD_BYTES = 64 * 1024 * 1024


def _range_bounds(header: str, total: int) -> tuple[int, int] | None:
    """One bounded HTTP byte range; support tail probes without guessing EOF."""
    match = _RANGE.fullmatch(header.strip())
    if match is None or total <= 0:
        return None
    first, last = match.groups()
    if not first:
        if not last or int(last) == 0:
            return None
        return max(0, total - int(last)), total - 1
    start = int(first)
    end = int(last) if last else total - 1
    if start >= total or end < start:
        return None
    return start, min(end, total - 1)


class NotYetArrived(Stalled):
    """The requested offset is far beyond the sequential upload frontier."""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "GrowingServer"

    def log_message(self, *_args) -> None:  # silence stderr noise
        return

    def _source(self):
        token = self.path.lstrip("/").split("?", 1)[0]
        src = self.server.sources.get(token)
        if src is None:
            self.send_error(404)
        return src

    def do_HEAD(self) -> None:  # noqa: N802
        self._serve(head=True)

    def do_GET(self) -> None:  # noqa: N802
        self._serve(head=False)

    def _serve(self, *, head: bool) -> None:
        src = self._source()
        if src is None:
            return
        total = int(src.total)
        start, end = 0, total - 1
        status = 200
        range_window = getattr(src, "http_range_window", None)
        header = self.headers.get("Range")
        if header is not None:
            bounds = _range_bounds(header, total)
            if bounds is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = bounds
            status = 206
        if (type(range_window) is int and range_window > 0
                and end - start + 1 > range_window):
            end = start + range_window - 1
            # A bounded browser response is a real partial response, even
            # when the decoder omitted an end offset (or the Range header).
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()
        if head:
            return
        pos = start
        self._accepted, self._refusals, self._recent = 0, 0, deque(maxlen=4)
        self._last_accept = time.monotonic()
        try:
            while pos <= end:
                data = src.read(pos, min(CHUNK, end - pos + 1),
                                wait=self.server.wait, stall=self.server.stall)
                if not data:
                    # The advertised range is not complete. Close the socket
                    # immediately; keeping HTTP/1.1 alive strands the client
                    # waiting for bytes (or lets another response corrupt it).
                    self._record_give_up("source returned no data")
                    self.close_connection = True
                    return
                self._send_body(memoryview(data))
                pos += len(data)
        except (Stalled, Cancelled, Superseded, OSError) as exc:
            # Short body with a fixed Content-Length: the client sees a clean
            # failure it can retry/reconnect, never silently truncated media.
            self._record_give_up(repr(exc))
            self.close_connection = True

    def _record_give_up(self, reason: str) -> None:
        """Keep why a body was cut short; the client only ever sees EOF (#9954)."""
        try:
            send_buffer = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
        except OSError:
            send_buffer = None
        self.server.give_ups.append({
            "reason": reason, "body_accepted": self._accepted,
            "since_last_accept": round(time.monotonic() - self._last_accept, 3),
            "refusals": self._refusals, "recent_accepts": list(self._recent),
            "at": time.monotonic(),
            "send_buffer": send_buffer})

    def _send_body(self, view: memoryview) -> None:
        """Send all of *view*; fail only after a full send wait with no byte accepted."""
        # Headers are already flushed: wfile is unbuffered.
        conn = self.connection
        conn.setblocking(False)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(conn, selectors.EVENT_WRITE)
                deadline = time.monotonic() + self.server.send_wait
                while view:
                    try:
                        sent = conn.send(view[:SEND_SLICE])
                    except BlockingIOError:
                        self._refusals += 1
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("reader stopped") from None
                        selector.select(min(remaining, SEND_RETRY_SECONDS))
                    else:
                        if sent <= 0:
                            raise ConnectionError("reader stopped accepting bytes")
                        view = view[sent:]
                        self._accepted += sent
                        self._recent.append(sent)
                        self._last_accept = time.monotonic()
                        deadline = self._last_accept + self.server.send_wait
        finally:
            conn.settimeout(self.server.wait)


class GrowingServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *, wait: float = READ_WAIT_SECONDS, stall: float = 30.0,
                 send_wait: float | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.sources: dict[str, object] = {}
        self.give_ups: deque[dict] = deque(maxlen=8)  # newest short bodies, for diagnosis
        self.wait, self.stall = wait, stall
        self.send_wait = wait if send_wait is None else send_wait
        self._scope: task_runtime.Scope | None = None
        self._readers = threading.BoundedSemaphore(MAX_READERS)

    def process_request(self, request, client_address) -> None:
        if not self._readers.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(self.wait)
            request.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER)
            super().process_request(request, client_address)
        except BaseException:  # noqa: BLE001 - release reader capacity, then preserve the admission failure
            self._readers.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._readers.release()

    def start(self) -> None:
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        runtime.spawn_daemon("growing-http", self._scope, self._serve)

    def _serve(self, scope: task_runtime.Scope) -> None:
        # Poll instead of serve_forever so the runtime owns the loop and can cancel it.
        self.timeout = 0.25
        while not scope.cancelled:
            try:
                self.handle_request()
            except OSError:
                return  # the listening socket closed during shutdown

    def add(self, source) -> str:
        """Register *source* (has ``total`` and ``read``); returns its URL."""
        token = secrets.token_urlsafe(24)
        self.sources[token] = source
        return f"http://127.0.0.1:{self.server_address[1]}/{token}"

    def remove(self, url: str) -> None:
        self.sources.pop(url.rsplit("/", 1)[-1], None)

    def close(self) -> None:
        if self._scope is not None:
            self._scope.cancel()
        self.server_close()


# Seconds a stalled read waits once the far-ahead index's guest has stopped serving.
GUEST_GONE_STALL = 5.0


class PartialFile:
    """``Growing``-compatible reader over a file another thread is appending to.

    ``progress()`` returns ``(bytes_received, last_write_time)``;
    ``cancelled()`` says the upload was discarded. With ``changed``, the
    writer publishes its watermark and notifies under that condition, so a
    paused upload blocks without a polling loop.
    """

    def __init__(self, path, total: int, progress, cancelled=lambda: False, *,
                 changed: threading.Condition | None = None, clock=None) -> None:
        self.path, self.total = str(path), int(total)
        self._progress, self._cancelled = progress, cancelled
        self._changed = changed
        self._clock = clock or time.time
        # Optional on-demand range server for far-ahead reads: has ``serving()``
        # and ``read(pos, n, *, wait, stall)`` (browser_range_transport.RangeSession).
        self.index = None
        self.index_bounds: tuple[int, int] | None = None  # validated moov interval, end exclusive

    def read(self, pos: int, n: int, *, wait: float = 10.0, stall: float = 30.0) -> bytes:
        n = max(1, min(int(n), 8 * 1024 * 1024))
        deadline = time.monotonic() + wait
        while True:
            if self._changed is None:
                if self._cancelled():
                    raise Cancelled()
                if pos >= self.total:
                    return b""
                received, last = self._progress()
                if pos < received:
                    n = min(n, received - pos)
                    break
                if pos - received > FAR_AHEAD_BYTES or self._near_index_ready(pos):
                    break  # decided below, outside the producer's lock
                remaining = min(deadline - time.monotonic(),
                                self._stall_bound(stall) - (self._clock() - last))
                if remaining <= 0:
                    raise Stalled()
                time.sleep(min(remaining, 0.05))
                continue

            # The producer publishes the watermark and notifies while holding
            # this same condition, so the check and wait cannot lose a wake-up.
            with self._changed:
                if self._cancelled():
                    raise Cancelled()
                if pos >= self.total:
                    return b""
                received, last = self._progress()
                if pos < received:
                    n = min(n, received - pos)
                    break
                if pos - received > FAR_AHEAD_BYTES or self._near_index_ready(pos):
                    break  # decided below, outside the producer's lock
                remaining = min(deadline - time.monotonic(),
                                self._stall_bound(stall) - (self._clock() - last))
                if remaining <= 0:
                    raise Stalled()
                self._changed.wait(remaining)
        if pos >= received:
            # Far ahead of the frontier: ask the uploader for exactly this block,
            # or refuse at once so the demuxer continues without it.
            bounds = self.index_bounds
            if bounds is not None and bounds[0] <= pos < bounds[1]:
                n = min(n, bounds[1] - pos)
            try:
                if not self._index_serving():
                    raise NotYetArrived()
                return self.index.read(pos, n, wait=wait, stall=stall)
            except (Cancelled, Stalled):
                # Completion retires the browser channel even with a range in
                # flight. Only the fully arrived local source can take over.
                if self._cancelled():
                    raise Cancelled() from None
                if not self.complete():
                    raise
                n = min(n, self.total - pos)
        with open(self.path, "rb") as f:
            f.seek(pos)
            return f.read(n)

    def _near_index_ready(self, pos: int) -> bool:
        # Only the admitted index may bypass the sequential frontier. The
        # heartbeat is nonblocking; actual range I/O stays outside the lock.
        bounds, index = self.index_bounds, self.index
        if bounds is None or not bounds[0] <= pos < bounds[1] or index is None:
            return False
        try:
            return bool(index.is_serving())
        except Exception:  # noqa: BLE001 - continue normal sequential buffering
            return False

    def _stall_bound(self, stall: float) -> float:
        """Shorter stall once the guest that fed the far-ahead index has gone."""
        index = self.index
        if index is None:
            return stall
        try:
            gone = not index.is_serving()
        except Exception:  # noqa: BLE001 - unknown state keeps the full stall
            return stall
        return min(stall, GUEST_GONE_STALL) if gone else stall

    def _index_serving(self) -> bool:
        index = self.index
        try:
            return index is not None and bool(index.serving())
        except Exception:  # noqa: BLE001 - a broken side channel only disables the fast path
            return False

    def complete(self) -> bool:
        """Whether the producer has published every byte of this source."""
        received, _last = self._progress()
        return received >= self.total


_ARRIVING: dict[str, object] = {}
_INPUT_URLS: dict[str, str] = {}
_MAX_ARRIVING = 8
_shared: GrowingServer | None = None
_lock = threading.Lock()


def register(path, source) -> bool:
    """Remember an arriving path, or reject it when all bounded slots are used.

    Never evict a live candidate: its imminent FFmpeg lookup would otherwise
    fall back to the partial file and mistake a temporary EOF for completion.
    """
    with _lock:
        key = str(path)
        if key in _ARRIVING:
            if key in _INPUT_URLS and _ARRIVING[key] is not source:
                return False
            _ARRIVING[key] = source
            return True
        if len(_ARRIVING) >= _MAX_ARRIVING:
            return False
        _ARRIVING[key] = source
        return True


def unregister(path) -> None:
    with _lock:
        key = str(path)
        _ARRIVING.pop(key, None)
        url = _INPUT_URLS.pop(key, None)
        if url is not None and _shared is not None:
            _shared.remove(url)


def release_for(path) -> None:
    """Release the FFmpeg URL; keep an incomplete source available for recovery."""
    with _lock:
        key = str(path)
        source = _ARRIVING.get(key)
        url = _INPUT_URLS.pop(key, None)
        if source is not None:
            finished = getattr(source, "complete", None)
            if callable(finished):
                try:
                    if finished():
                        _ARRIVING.pop(key, None)
                except Exception:  # noqa: BLE001 - retain source if completion is unknown
                    pass
        if url is not None and _shared is not None:
            _shared.remove(url)


def is_arriving(path) -> bool:
    with _lock:
        return str(path) in _ARRIVING


def is_incomplete(path) -> bool | None:
    """Whether a registered source still lacks bytes; None when *path* is not registered.

    ``is_arriving`` says the path is held. A held upload can have finished (#10597)."""
    with _lock:
        source = _ARRIVING.get(str(path))
    if source is None:
        return None
    finished = getattr(source, "complete", None)
    try:
        return not (callable(finished) and finished())
    except Exception:  # noqa: BLE001 - unknown completion is still arriving
        return True


def _publish_locked(source) -> str:
    global _shared
    if _shared is None:
        _shared = GrowingServer(send_wait=SEND_WAIT_SECONDS)
        _shared.start()
    return _shared.add(source)


def publish(source) -> str:
    """Expose a source whose lifetime is owned by the caller."""
    with _lock:
        return _publish_locked(source)


def unpublish(url: str) -> None:
    """Refuse new reads through a retired source URL."""
    with _lock:
        if _shared is not None:
            _shared.remove(url)


def shutdown() -> None:
    """Stop the shared loopback server and drop every registered source.

    The server is process-wide (one listener for all arriving uploads and
    browser ranges), so it must be stopped explicitly on full exit and between
    tests; otherwise a listener outlives the work that started it. Idempotent:
    the next ``publish`` starts a fresh server.
    """
    global _shared
    with _lock:
        server, _shared = _shared, None
        _ARRIVING.clear()
        _INPUT_URLS.clear()
    if server is not None:
        server.close()


def input_for(path) -> str:
    """URL ffmpeg should read for *path* while it arrives, else the path itself."""
    with _lock:
        key = str(path)
        source = _ARRIVING.get(key)
        if source is None:
            return str(path)
        existing = _INPUT_URLS.get(key)
        if existing is not None:
            return existing
        url = _publish_locked(source)
        _INPUT_URLS[key] = url
        return url
