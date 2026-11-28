"""Loopback Range server for a still-arriving upload (#768).

ffmpeg reads ``http://127.0.0.1:<port>/<token>`` instead of the partial file, so
a slow or paused upload makes the read *wait* (``Growing.read``) instead of
hitting EOF and ending the stream. Seeks work (Range). Loopback only; the token
is random, per source, and never sent to the browser.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import secrets
import threading

from growing_file import Cancelled, Stalled, Superseded

_RANGE = re.compile(r"bytes=(\d{1,15})-(\d{0,15})\Z")
CHUNK = 1024 * 1024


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
        header = self.headers.get("Range")
        if header:
            m = _RANGE.match(header.strip())
            if not m or int(m.group(1)) >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = int(m.group(1))
            end = min(total - 1, int(m.group(2))) if m.group(2) else total - 1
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
        try:
            while pos <= end:
                data = src.read(pos, min(CHUNK, end - pos + 1),
                                wait=self.server.wait, stall=self.server.stall)
                if not data:
                    break
                self.wfile.write(data)
                pos += len(data)
        except (Stalled, Cancelled, Superseded, OSError):
            # Short body with a fixed Content-Length: the client sees a clean
            # failure it can retry/reconnect, never silently truncated media.
            self.close_connection = True


class GrowingServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *, wait: float = 10.0, stall: float = 30.0) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.sources: dict[str, object] = {}
        self.wait, self.stall = wait, stall
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.serve_forever, name="growing-http", daemon=True)
        self._thread.start()

    def add(self, source) -> str:
        """Register *source* (has ``total`` and ``read``); returns its URL."""
        token = secrets.token_urlsafe(24)
        self.sources[token] = source
        return f"http://127.0.0.1:{self.server_address[1]}/{token}"

    def remove(self, url: str) -> None:
        self.sources.pop(url.rsplit("/", 1)[-1], None)

    def close(self) -> None:
        self.shutdown()
        self.server_close()
