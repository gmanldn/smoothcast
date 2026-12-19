"""Request/response channel between full nodes over plain HTTP on the LAN (#405).

Implements the ``request`` half of ``mesh_ports.Transport`` for production:
a tiny stdlib HTTP server bound to the private interface (``POST /mesh/v1/rpc``)
and scoped shared-runtime workers for outgoing calls, so the mesh loop never blocks on a
socket. Incoming payloads are handed to the mesh loop thread and answered from
there, keeping every mesh callback serial. Only private-LAN sources are served;
bodies are capped; concurrency is capped. Pinned-certificate HTTPS for users who
want it is the optional ``mesh_transport`` path (#358). GTK-free.
"""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
import http.client
from http.server import BaseHTTPRequestHandler
import socket
import sys
import threading
import time

from http_listener import ThreadingHTTPServer
import mesh_model
from mesh_rpc import MAX_RPC_BYTES, RETRYABLE_BUSY
from mesh_rpc_timing import HandlerTimes
from mesh_udp import MAX_COMPLETION_PENDING, MeshLoop
import task_runtime

PATH = "/mesh/v1/rpc"
SERVE_TIMEOUT_S = 3.0
# Absolute budget to receive a request body. The socket timeout only bounds each
# idle gap, so a peer dripping one byte per interval could hold a connection
# slot (and its thread) for the whole body length (#1230).
REQUEST_READ_DEADLINE_S = 5.0
# Same absolute budget for the request line and headers, enforced by closing the socket.
HEADER_READ_DEADLINE_S = 5.0
MAX_CONCURRENT = 16
MAX_INBOUND_PENDING = 8
MAX_INBOUND_PROBE_PENDING = 4
# One peer may hold at most half of each inbound lane, so a slow or hostile peer cannot
# consume the admission every other peer needs (#1230).
MAX_INBOUND_PER_PEER = MAX_INBOUND_PENDING // 2
MAX_INBOUND_PROBE_PER_PEER = MAX_INBOUND_PROBE_PENDING // 2
CLIENT_WORKERS = 4
MAX_CLIENT_PENDING = 2 * CLIENT_WORKERS
PROBE_WORKERS = 2
MAX_PROBE_PENDING = 2 * PROBE_WORKERS
# The single transport may borrow only spare completion capacity for notices.
MAX_NOTICE_OVERFLOW = max(0, MAX_COMPLETION_PENDING - MAX_CLIENT_PENDING - MAX_PROBE_PENDING)
_PROBE_PREFIXES = (b"ping\n", b"pingreq\n")
# Replication (sync/push) carries bulk record batches. It may hold at most half of the
# routine client slots, so control commands such as acquisition assignment and cancel
# always find admission instead of queueing behind bulk transfers (#1230).
_BULK_PREFIXES = (b"sync\n", b"push\n")
MAX_CLIENT_BULK_PENDING = MAX_CLIENT_PENDING // 2
# Inbound: the same split, across all peers, so several peers replicating at once cannot
# take every routine callback slot that control commands need.
MAX_INBOUND_BULK_PENDING = MAX_INBOUND_PENDING // 2
BUSY_RETRY_AFTER_S = 1
_BUSY_RESPONSE = (b"HTTP/1.1 503 Service Unavailable\r\n"
                  b"Content-Length: 0\r\nConnection: close\r\n"
                  + f"Retry-After: {BUSY_RETRY_AFTER_S}\r\n\r\n".encode("ascii"))


class _InboundBusy(Exception):
    """The mesh loop has no remaining inbound admission capacity."""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, *args, **kwargs):
        # Admit connections before spawning a worker, including slow headers.
        self._connection_slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        # One source address may hold at most half the slots: a single slow or
        # hostile LAN peer must never starve every other peer's inbound RPC
        # (#4008). Accounting is per source host, so its ephemeral ports share one
        # fair share, and it is charged here, before any request data is read.
        self._per_source_cap = MAX_CONCURRENT // 2
        self._source_lock = threading.Lock()
        self._source_open: dict[str, int] = {}
        super().__init__(*args, **kwargs)

    @staticmethod
    def _source_key(client_address) -> str | None:
        """The peer's address, never its ephemeral port; None when unknown."""
        if isinstance(client_address, tuple) and client_address and isinstance(client_address[0], str):
            return client_address[0]
        return None

    def _acquire_source(self, source: str) -> bool:
        with self._source_lock:
            held = self._source_open.get(source, 0)
            if held >= self._per_source_cap:
                return False
            self._source_open[source] = held + 1
            return True

    def _release_source(self, source: str) -> None:
        with self._source_lock:
            left = self._source_open.get(source, 0) - 1
            if left > 0:
                self._source_open[source] = left
            else:
                self._source_open.pop(source, None)

    def process_request(self, request, client_address):
        source = self._source_key(client_address)
        if source is not None and not self._acquire_source(source):
            # This source already holds its fair share: refuse before any worker.
            self._reject_busy(request)
            return
        if not self._connection_slots.acquire(blocking=False):
            if source is not None:
                self._release_source(source)
            self._reject_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:  # noqa: BLE001 - return admission on thread-start failure
            self._connection_slots.release()
            if source is not None:
                self._release_source(source)
            raise

    def handle_error(self, request, client_address):
        """Peers that vanish mid-exchange are routine on a LAN: no stderr traceback."""
        if isinstance(sys.exc_info()[1], OSError):
            return
        super().handle_error(request, client_address)

    def _reject_busy(self, request) -> None:
        """Tell an unadmitted client to retry, without starting a worker."""
        try:
            request.settimeout(0.1)
            request.sendall(_BUSY_RESPONSE)
        except OSError:
            # A peer may close or stall before the bounded response is sent.
            pass
        finally:
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()
            source = self._source_key(client_address)
            if source is not None:
                self._release_source(source)


class HttpRpc:
    def __init__(self, loop: MeshLoop, bind_ip: str, port: int = 0) -> None:
        if not mesh_model.is_lan_address(bind_ip):
            raise ValueError("bind_ip must be a private LAN IPv4 address")
        self._loop = loop
        self._handler: Callable[[str, bytes], bytes | None] | None = None
        # Retain admission until the queued callback actually retires, even
        # when its HTTP waiter has already timed out.
        self._inbound_slots = threading.BoundedSemaphore(MAX_INBOUND_PENDING)
        self._inbound_probe_slots = threading.BoundedSemaphore(MAX_INBOUND_PROBE_PENDING)
        self._peer_lock = threading.Lock()
        self._peer_pending: dict[tuple[bool, str], int] = {}
        self._inbound_bulk = 0
        self._client_slots = threading.BoundedSemaphore(MAX_CLIENT_PENDING)
        self._probe_slots = threading.BoundedSemaphore(MAX_PROBE_PENDING)
        self._notice_slots = threading.BoundedSemaphore(MAX_NOTICE_OVERFLOW)
        self._client_lock = threading.Lock()
        self._bulk_pending = 0
        self._client_scopes: dict[Future, task_runtime.Scope] = {}
        self._pending_client_scopes: set[task_runtime.Scope] = set()
        self._closed = False
        self.completion_refused = 0
        # How long an admitted request waits before it runs, per lane (#1230). Urgent is the
        # reserved probe lane; routine shares the loop with everything else.
        self.queue_delay = HandlerTimes()
        for lane in ("urgent", "routine", "client", "client_probe"):  # in and out, probe vs rest
            self.queue_delay.track(lane)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 5
            server_version = "SmoothCastMesh"
            sys_version = ""

            def log_message(self, *_a: object) -> None:
                return

            def _reply(self, status: int, body: bytes = b"", *,
                       retry_after: int | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                if retry_after is not None:
                    self.send_header("Retry-After", str(retry_after))
                self.end_headers()
                if body:
                    self.wfile.write(body)
                self.close_connection = True

            def handle_one_request(self) -> None:
                # The per-recv socket timeout resets on every byte, so a header drip
                # would hold this slot forever; cut the connection at an absolute deadline.
                def expire() -> None:
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

                self._header_timer = timer = threading.Timer(HEADER_READ_DEADLINE_S, expire)
                timer.daemon = True
                timer.start()
                try:
                    super().handle_one_request()
                finally:
                    timer.cancel()

            def _read_body(self, length: int) -> bytes:
                """Read the body within one absolute deadline, not per idle gap."""
                deadline = time.monotonic() + REQUEST_READ_DEADLINE_S
                chunks: list[bytes] = []
                left = length
                try:
                    while left > 0:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("request body deadline")
                        self.connection.settimeout(min(remaining, float(self.timeout)))
                        chunk = self.rfile.read1(left)
                        if not chunk:
                            break
                        chunks.append(chunk)
                        left -= len(chunk)
                finally:
                    # The reply to an accepted request must not inherit a nearly spent budget.
                    self.connection.settimeout(float(self.timeout))
                return b"".join(chunks)

            def do_POST(self) -> None:  # noqa: N802
                timer = getattr(self, "_header_timer", None)
                if timer is not None:
                    timer.cancel()  # headers are in; the body has its own deadline
                source = self.client_address[0]
                if self.path != PATH or not mesh_model.is_lan_address(source):
                    return self._reply(403)
                raw_length = (self.headers.get("Content-Length") or "").strip()
                # Strict ASCII digits: int() would also take "+4", "1_0" or a signed value.
                if not (raw_length.isascii() and raw_length.isdigit()):
                    return self._reply(400)
                # Bound conversion before int(): very long decimal headers can
                # otherwise raise (or consume excessive CPU on older Python).
                digits = raw_length.lstrip("0") or "0"
                if len(digits) > len(str(MAX_RPC_BYTES)):
                    return self._reply(413)
                length = int(digits)
                if length > MAX_RPC_BYTES:
                    return self._reply(413)
                try:
                    payload = self._read_body(length)
                except OSError:  # slow, dripping or reset sender: drop quietly, no traceback
                    self.close_connection = True
                    return None
                if len(payload) != length:
                    return self._reply(400)
                try:
                    reply = outer._call(source, payload)
                except _InboundBusy:
                    return self._reply(503, retry_after=BUSY_RETRY_AFTER_S)
                if reply is None:
                    return self._reply(204)
                self._reply(200, reply)

            do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = (  # noqa: N815
                lambda self: self._reply(405))

        self._server = _Server((bind_ip, port), Handler)
        self.port = int(self._server.server_address[1])
        self._runtime = task_runtime.shared()
        self._server_scope = self._runtime.scope()
        thread = self._runtime.spawn_daemon(
            "mesh-http-server", self._server_scope,
            lambda _scope: self._server.serve_forever(poll_interval=0.1),
            thread_name="smoothcast-mesh-http")
        if thread is None:
            self._server.server_close()
            raise RuntimeError("mesh HTTP server runtime is closed")
        self._thread = thread

    # -- server side ---------------------------------------------------------
    def set_handler(self, handler: Callable[[str, bytes], bytes | None] | None) -> None:
        self._handler = handler

    def _call(self, source: str, payload: bytes) -> bytes | None:
        if self._closed:
            return None
        # Reserve callback admission for the existing membership probes.
        # The router still validates/rate-limits every message; the prefix
        # only selects a bounded lane, never grants permission.
        probe = payload.startswith(_PROBE_PREFIXES)
        slots = self._inbound_probe_slots if probe else self._inbound_slots
        peer_key = (probe, source)
        cap = MAX_INBOUND_PROBE_PER_PEER if probe else MAX_INBOUND_PER_PEER
        bulk = payload.startswith(_BULK_PREFIXES)
        with self._peer_lock:
            if self._peer_pending.get(peer_key, 0) >= cap:
                raise _InboundBusy()
            if bulk and self._inbound_bulk >= MAX_INBOUND_BULK_PENDING:
                raise _InboundBusy()
            if not slots.acquire(blocking=False):
                raise _InboundBusy()
            if bulk:
                self._inbound_bulk += 1
            self._peer_pending[peer_key] = self._peer_pending.get(peer_key, 0) + 1
        done = threading.Event()

        def release_slot() -> None:
            with self._peer_lock:
                if bulk:
                    self._inbound_bulk -= 1
                left = self._peer_pending.get(peer_key, 0) - 1
                if left > 0:
                    self._peer_pending[peer_key] = left
                else:
                    self._peer_pending.pop(peer_key, None)
            slots.release()

        box: list[bytes | None] = []
        queued_at = time.monotonic()
        deadline = queued_at + SERVE_TIMEOUT_S
        lane = "urgent" if probe else "routine"

        def run() -> None:
            try:
                self.queue_delay.note(lane, time.monotonic() - queued_at)
                # A queued RPC must not mutate a retired generation or run
                # after the caller has already timed out.
                if self._closed or time.monotonic() >= deadline:
                    return
                handler = self._handler
                box.append(handler(source, payload) if handler is not None else None)
            except Exception:  # noqa: BLE001 - handler failure becomes an empty reply
                box.append(None)
            finally:
                release_slot()
                done.set()

        try:
            if probe:
                if not self._loop.call_soon_urgent(run):
                    raise _InboundBusy()
            elif self._loop.call_soon_threadsafe(run) is False:
                # A saturated timer heap returns a cancelled handle, not an
                # exception. No callback will retire this admission charge.
                raise _InboundBusy()
        except Exception:  # noqa: BLE001 - release inbound capacity, then preserve the scheduling failure
            release_slot()
            raise
        if not done.wait(max(0.0, deadline - time.monotonic())):
            return None
        return box[0] if box else None

    # -- client side ------------------------------------------------------------
    def _post_result(self, callback: Callable[[bytes | None, str | None], None],
                     reply: bytes | None, error: str | None, *,
                     urgent: bool = False,
                     retire: Callable[[], None] | None = None) -> None:
        def release() -> None:
            nonlocal retire
            if retire is not None:
                fn, retire = retire, None
                fn()

        if self._closed:
            release()
            return

        def deliver() -> None:
            # Admission includes queued completions, not just socket work.
            # Release before invoking the callback so it may issue a new RPC.
            release()
            if not self._closed:
                callback(reply, error)

        try:
            if urgent and self._loop.call_soon_urgent(deliver):
                return
            # Charged receipts already occupy one of this transport's 12
            # client/probe slots. Prefer the independent 16-slot completion
            # lane even when ordinary timers can still accept work: a receipt
            # must not queue behind thousands of unrelated due timers.
            if retire is not None and self._loop.call_soon_completion(deliver):
                return
            # Preserve ordinary admission for notices and refused charged receipts.
            if self._loop.call_soon_threadsafe(deliver) is not False:
                return
            # Only undispatched failures may borrow the spare completion slots.
            # Charge until delivery, preserving capacity for every accepted RPC.
            if (retire is None and reply is None and error in {RETRYABLE_BUSY, "unreachable"}
                    and self._notice_slots.acquire(blocking=False)):
                retire = self._notice_slots.release
                if self._loop.call_soon_completion(deliver):
                    return
            # Closed generation or exhausted bounded capacity. Never call
            # mesh state from a network worker, or report retryable busy
            # for an operation that may already have reached the peer.
            release()
            with self._client_lock:
                self.completion_refused += 1
        except Exception:  # noqa: BLE001 - release the admission charge on any delivery failure, then re-raise
            release()
            raise

    def request(self, address: str, payload: bytes,
                callback: Callable[[bytes | None, str | None], None],
                timeout: float = 3.0) -> None:
        host, _, port = address.partition(":")
        # Preserve zero padding, but never convert an unbounded peer-supplied integer.
        port = port.lstrip("0") or "0"
        if (len(port) > 5 or not (port.isascii() and port.isdigit()) or not 0 < int(port) < 65536
                or not mesh_model.is_lan_address(host)):
            self._post_result(callback, None, "unreachable")
            return
        # ThreadPoolExecutor caps running tasks, not its pending queue.
        # Reject overload rather than accumulate obsolete RPCs behind slow peers.
        # Failure detection must not wait behind replication/acquisition RPCs.
        # Classify only locally generated existing membership message kinds;
        # this grants no additional network permission or authority.
        probe = payload.startswith(_PROBE_PREFIXES)
        slots = self._probe_slots if probe else self._client_slots
        work_class = "network_probe" if probe else "network"
        bulk = payload.startswith(_BULK_PREFIXES)
        with self._client_lock:
            if self._closed:
                return
            accepted = not (bulk and self._bulk_pending >= MAX_CLIENT_BULK_PENDING)
            accepted = accepted and slots.acquire(blocking=False)
            if accepted:
                if bulk:
                    self._bulk_pending += 1
                scope = self._runtime.scope(deadline=max(0.01, timeout))
                self._pending_client_scopes.add(scope)
        if not accepted:
            self._post_result(callback, None, RETRYABLE_BUSY)
            return
        queued_at = time.monotonic()
        deadline = queued_at + timeout

        def retire() -> None:
            if bulk:
                with self._client_lock:
                    self._bulk_pending -= 1
            slots.release()

        def work() -> tuple[bytes | None, str | None]:
            self.queue_delay.note("client_probe" if probe else "client", time.monotonic() - queued_at)
            remaining = deadline - time.monotonic()
            if self._closed:
                return None, "closed"
            if remaining <= 0:
                return None, "timeout"
            conn = http.client.HTTPConnection(host, int(port), timeout=remaining)
            try:
                conn.request("POST", PATH, body=payload,
                             headers={"Content-Type": "application/octet-stream"})
                response = conn.getresponse()
                body = response.read(MAX_RPC_BYTES + 1)
                if response.status == 200 and len(body) <= MAX_RPC_BYTES:
                    return body, None
                if response.status == 503:
                    return None, RETRYABLE_BUSY
                return None, "refused" if response.status in {204, 403} else "failed"
            except TimeoutError:
                return None, "timeout"
            except OSError:
                return None, "unreachable"
            finally:
                conn.close()

        def guarded(_scope: task_runtime.Scope) -> tuple[bytes | None, str | None]:
            try:
                return work()
            except Exception:  # noqa: BLE001 - transport exceptions become a failed reply
                return None, "failed"

        def deliver(future: Future) -> None:
            with self._client_lock:
                completed_scope = self._client_scopes.pop(future, None)
            if completed_scope is not None:
                completed_scope.cancel()
            try:
                result = future.result()
                reply, error = result if result is not None else (
                    None, "closed" if self._closed else "timeout")
            except Exception:  # noqa: BLE001 - future failure becomes a failed reply
                reply, error = None, "failed"
            self._post_result(callback, reply, error, urgent=probe, retire=retire)

        future = self._runtime.submit(work_class, scope, guarded)
        if future is None:
            with self._client_lock:
                self._pending_client_scopes.discard(scope)
            scope.cancel()
            self._post_result(callback, None, "closed", urgent=probe, retire=retire)
        else:
            with self._client_lock:
                self._pending_client_scopes.discard(scope)
                if not self._closed:
                    self._client_scopes[future] = scope
                else:
                    scope.cancel()
                    future.cancel()
            future.add_done_callback(deliver)

    def close(self) -> None:
        if self._closed:
            return
        with self._client_lock:
            if self._closed:
                return
            self._closed = True
            active = tuple(self._client_scopes.items())
            pending = tuple(self._pending_client_scopes)
        self._handler = None
        self._server.shutdown()
        self._server_scope.cancel()
        self._server.server_close()
        self._thread.join(2)
        for scope in pending:
            scope.cancel()
        for future, scope in active:
            scope.cancel()
            future.cancel()
