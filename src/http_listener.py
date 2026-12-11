"""HTTP listeners that bind without a name lookup (#4052). GTK-free, stdlib only.

``http.server.HTTPServer.server_bind`` fills ``server_name`` with
``socket.getfqdn(host)``: a reverse DNS lookup of the bound address (or of this
host's own name for a wildcard bind). Nothing in SmoothCast reads ``server_name``,
but on hosted macOS that lookup stalled about 35 s in each fresh process, so the
headless daemon's portal, the HLS server and every loopback helper came up late or
missed their startup budgets. Every SmoothCast HTTP listener uses these classes so a
bind is only a bind; ``server_name`` is the literal bound address.
"""
from __future__ import annotations

import http.server
import socket
import socketserver
import task_runtime


class _NoLookupBind:
    """``server_bind`` without ``getfqdn``: binding a socket never waits on DNS."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # type: ignore[arg-type]
        host, port = self.server_address[:2]  # type: ignore[attr-defined]
        self.server_name = str(host)
        self.server_port = int(port)


# An idle accept loop only needs to wake to notice a stop request. Polling a
# stop flag every 50-100 ms costs 600-1200 wakeups a minute per listener on an
# idle daemon (#5609), so the loop sleeps long and ``shutdown`` wakes it itself.
IDLE_POLL_SECONDS = 2.0
_WAKE_RETRY_SECONDS = 0.2
# Listener stops can run while the shared runtime is closing, so they own a runtime that is never shut
# down; it holds no thread until a stop is requested.
_STOPPER = task_runtime.Runtime()


class _PromptShutdown:
    """Long idle poll in ``serve_forever``; ``shutdown`` wakes the accept loop."""

    _accept_loop_running = False

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self._accept_loop_running = True
        try:
            super().serve_forever(max(float(poll_interval), IDLE_POLL_SECONDS))  # type: ignore[misc]
        finally:
            self._accept_loop_running = False

    def _wake_accept_loop(self) -> None:
        host, port = self.server_address[:2]  # type: ignore[attr-defined]
        if host in ("", "0.0.0.0"):
            host = "127.0.0.1"
        elif host == "::":
            host = "::1"
        try:
            socket.create_connection((host, port), timeout=0.5).close()
        except OSError:
            return  # the long poll still ends the loop; shutdown is merely slower

    def shutdown(self) -> None:
        stopper = _STOPPER.spawn_daemon(
            "http-listener-stop", _STOPPER.scope(), lambda _scope: super(_PromptShutdown, self).shutdown(),  # type: ignore[misc]
            thread_name="http-listener-stop", run_after_cancel=True)
        assert stopper is not None  # the private runtime is never closed
        stopper.join(0.02)  # normally the flag is set by now: one wake is enough
        while stopper.is_alive():
            if self._accept_loop_running:
                self._wake_accept_loop()
            stopper.join(_WAKE_RETRY_SECONDS)


class HTTPServer(_PromptShutdown, _NoLookupBind, http.server.HTTPServer):
    pass


class ThreadingHTTPServer(_PromptShutdown, _NoLookupBind, http.server.ThreadingHTTPServer):
    pass
