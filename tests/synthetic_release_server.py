"""Scripted loopback release/update service for deterministic updater scenarios (#5104).

Serves per-path response scripts (revisions, 403/429/5xx faults, artifacts with
a deliberately wrong body) on 127.0.0.1 only. It mocks the external boundary;
production admission, identity and generation logic stay real in the tests that
point at it. It never contacts the network.
"""
from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _Fault:
    def __init__(self, status: int, retry_after: int | None = None) -> None:
        self.status, self.retry_after = status, retry_after


class SyntheticReleaseServer:
    def __init__(self, host: str = "127.0.0.1") -> None:
        if host != "127.0.0.1":
            raise ValueError("SyntheticReleaseServer may bind only to loopback")
        self.requests: list[tuple[str, str]] = []
        self.digests: dict[str, str] = {}
        self._scripts: dict[str, list] = {}
        self._cursor: dict[str, int] = {}
        self._blobs: dict[str, bytes] = {}
        self._lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                owner._serve(self)

        self._httpd = ThreadingHTTPServer((host, 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @staticmethod
    def fault(status: int, retry_after: int | None = None) -> _Fault:
        return _Fault(status, retry_after)

    def script(self, path: str, steps: list) -> None:
        with self._lock:
            self._scripts[path], self._cursor[path] = list(steps), 0

    def artifact(self, path: str, body: bytes, *, corrupt: bool = False) -> None:
        self.digests[path] = sha256_of(body)
        self._blobs[path] = body[:-1] + b"X" if corrupt and body else body

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def __enter__(self) -> SyntheticReleaseServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    def _serve(self, h: BaseHTTPRequestHandler) -> None:
        path = h.path
        with self._lock:
            self.requests.append(("GET", path))
            steps = self._scripts.get(path)
            blob = self._blobs.get(path)
            step = None
            if steps:
                i = self._cursor[path]
                step = steps[min(i, len(steps) - 1)]
                self._cursor[path] = i + 1
        if isinstance(step, _Fault):
            h.send_response(step.status)
            if step.retry_after is not None:
                h.send_header("Retry-After", str(step.retry_after))
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        if step is not None:
            body, ctype = json.dumps(step).encode(), "application/json"
        elif blob is not None:
            body, ctype = blob, "application/octet-stream"
        else:
            h.send_response(404)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        h.send_response(200)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)
