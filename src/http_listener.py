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
import socketserver


class _NoLookupBind:
    """``server_bind`` without ``getfqdn``: binding a socket never waits on DNS."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # type: ignore[arg-type]
        host, port = self.server_address[:2]  # type: ignore[attr-defined]
        self.server_name = str(host)
        self.server_port = int(port)


class HTTPServer(_NoLookupBind, http.server.HTTPServer):
    pass


class ThreadingHTTPServer(_NoLookupBind, http.server.ThreadingHTTPServer):
    pass
