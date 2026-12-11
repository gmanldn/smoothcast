"""DNS-free HTTP binding and interruptible idle accept loops (#4052, #5609).

Literal bound addresses avoid macOS reverse-DNS startup stalls. A private
socketpair wakes the accept loop on shutdown, without a helper thread or
a synthetic client request.
"""
from __future__ import annotations

import http.server
import selectors
import socket
import socketserver
import threading


class _NoLookupBind:
    """``server_bind`` without ``getfqdn``: binding a socket never waits on DNS."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # type: ignore[arg-type]
        host, port = self.server_address[:2]  # type: ignore[attr-defined]
        self.server_name = str(host)
        self.server_port = int(port)


# Keep idle wakeups low; a private socketpair wakes the selector on shutdown.
IDLE_POLL_SECONDS = 2.0


class _PromptShutdown:
    """Single-use listener lifecycle, including a stop racing initial startup."""

    def __init__(self, *args, **kwargs):
        self._stop_lock = threading.Lock()
        self._stopping = threading.Event()
        self._stopped = threading.Event()
        self._stopped.set()
        self._wake = None
        super().__init__(*args, **kwargs)

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        with self._stop_lock:
            if self._stopping.is_set():
                return
            if self._wake is not None:
                raise RuntimeError("listener already serving")
            reader, writer = socket.socketpair()
            self._wake = writer
            self._stopped.clear()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(self, selectors.EVENT_READ)
                selector.register(reader, selectors.EVENT_READ)
                while not self._stopping.is_set():
                    ready = selector.select(max(float(poll_interval), IDLE_POLL_SECONDS))
                    if self._stopping.is_set():
                        break
                    if any(key.fileobj is self for key, _ in ready):
                        self._handle_request_noblock()
                    self.service_actions()
        finally:
            with self._stop_lock:
                self._wake = None
                reader.close()
                writer.close()
                self._stopped.set()

    def shutdown(self) -> None:
        # Like socketserver.shutdown, call from outside the serving thread.
        with self._stop_lock:
            if not self._stopping.is_set():
                self._stopping.set()
                if self._wake is not None:
                    self._wake.send(b"x")
        self._stopped.wait()


class HTTPServer(_PromptShutdown, _NoLookupBind, http.server.HTTPServer):
    pass


class ThreadingHTTPServer(_PromptShutdown, _NoLookupBind, http.server.ThreadingHTTPServer):
    pass
