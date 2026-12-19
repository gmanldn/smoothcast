"""#692: Portal.stop() stays within its budget while clients hold open connections."""
from __future__ import annotations

import socket
import time

import portal

PIN = "246810"
GRACEFUL_BUDGET_S = 1.0


def _stop_with_hung_clients(count: int) -> float:
    server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, lambda *_args: {})
    runtime = portal.task_runtime.shared()
    scope = runtime.scope()
    thread = runtime.spawn_daemon(
        "portal-test-server", scope, lambda _scope: server.serve_forever(poll_interval=0.01))
    host = object.__new__(portal.Portal)
    host.server, host.thread, host._server_scope = server, thread, scope
    host.peers = host._zeroconf = host._service_info = None
    clients = []
    try:
        for _ in range(count):
            # A half-sent request line leaves the handler blocked reading (slow client).
            client = socket.create_connection(server.server_address, timeout=2)
            client.sendall(b"GET /api/status HTT")
            clients.append(client)
        time.sleep(0.2)  # let the server accept and park each handler
        started = time.monotonic()
        host.stop()
        elapsed = time.monotonic() - started
        assert not thread.is_alive()
        return elapsed
    finally:
        for client in clients:
            client.close()


def test_stop_within_graceful_budget_with_hung_open_connections():
    assert _stop_with_hung_clients(8) < GRACEFUL_BUDGET_S
