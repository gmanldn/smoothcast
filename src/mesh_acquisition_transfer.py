"""Move one verified acquired file from a worker to the room host (#589).

Worker: :class:`TransferServer` is a tiny LAN-only HTTP server that serves
*only* files a job explicitly registered, each behind its own random ticket
token (constant-time compared, revocable, expiring), with single ``Range``
resume. Host: :func:`fetch` streams to a private temp file, bounds size and time,
and publishes it only after the byte count AND SHA-256 equal the executor's
reported values. :class:`TransferHost` then asks the ledger to enqueue exactly
once and delivers the verified local copy. A partial or mismatching file is
never delivered, never queued and never left behind.

GTK-free; LAN addresses only (``mesh_model.is_lan_address``).
"""
from __future__ import annotations

from collections.abc import Callable
import hmac
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import re
import secrets
import threading
import time

from http_listener import ThreadingHTTPServer
import mesh_acquisition_assignment as core
# Public names stay importable from here; each concern now has its own module (#5527).
from mesh_acquisition_fetch import (  # noqa: F401 - re-exported
    CHUNK, SEND_CHUNK, TransferCancelled, TransferError, fetch)
from mesh_acquisition_names import (  # noqa: F401 - re-exported
    MAX_NAME_BYTES, MAX_NAME_CHARS, MEDIA_EXTENSIONS, display_name)
from mesh_acquisition_pacing import _BackgroundPacer, background_rate
import mesh_acquisition_rpc as wire
import mesh_model
import network_conditions
import task_runtime

TICKET_SECONDS = 900.0
MAX_CONCURRENT = 2
_PATH = re.compile(r"/acq/([A-Za-z0-9_-]{8,64})/([A-Za-z0-9_-]{16,64})\Z")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}\Z")
_RANGE = re.compile(r"bytes=(\d{1,19})-\Z")
class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 8


class TransferServer:
    def __init__(self, bind_ip: str, port: int = 0, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if not mesh_model.is_lan_address(bind_ip):
            raise ValueError("bind_ip must be a private LAN IPv4 address")
        self._clock = clock
        self._lock = threading.Lock()
        self._tickets: dict[str, tuple[str, Path, int, float]] = {}  # job -> (token, file, size, expiry)
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        self._active_transfers = 0
        self._bytes_sent = 0
        self._closing = threading.Event()
        sampler = network_conditions.Sampler()
        self._control_pressure: Callable[[], bool] = lambda: False
        self._pacer = _BackgroundPacer(lambda: background_rate(
            sampler.sample(bind_ip), control_pressure=self._control_pressure()))
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 10
            server_version = "SmoothCastMesh"
            sys_version = ""

            def log_message(self, *_a: object) -> None:
                return

            def _fail(self, status: int) -> None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

            def do_GET(self) -> None:  # noqa: N802
                if not mesh_model.is_lan_address(self.client_address[0]):
                    return self._fail(403)
                match = _PATH.fullmatch(self.path)
                entry = outer._lookup(match.group(1), match.group(2)) if match else None
                if entry is None:
                    return self._fail(404)  # unknown job, wrong token and expiry are indistinguishable
                path, size = entry
                job, token = match.group(1), match.group(2)
                start = 0
                requested = self.headers.get("Range")
                if requested is not None:
                    ranged = _RANGE.fullmatch(requested.strip())
                    if ranged is None or int(ranged.group(1)) >= size:
                        return self._fail(416)
                    start = int(ranged.group(1))
                if not outer._slots.acquire(blocking=False):
                    return self._fail(503)
                with outer._lock:
                    outer._active_transfers += 1
                try:
                    with open(path, "rb") as stream:
                        stream.seek(start)
                        self.send_response(206 if requested else 200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Length", str(size - start))
                        if requested:
                            self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        remaining = size - start
                        while remaining > 0 and outer._ticket_current(job, token):
                            chunk = stream.read(min(SEND_CHUNK, remaining))
                            if not chunk or not outer._pacer.admit(len(chunk), outer._closing.wait):
                                break
                            if not outer._ticket_current(job, token):
                                break
                            self.wfile.write(chunk)
                            with outer._lock:
                                outer._bytes_sent += len(chunk)
                            remaining -= len(chunk)
                except OSError:
                    pass
                finally:
                    with outer._lock:
                        outer._active_transfers -= 1
                    outer._slots.release()
                    self.close_connection = True

            do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = (  # noqa: N815
                lambda self: self._fail(405))

        self._server = _Server((bind_ip, port), Handler)
        self.port = int(self._server.server_address[1])
        self._runtime = task_runtime.shared()
        self._server_scope = self._runtime.scope()
        thread = self._runtime.spawn_daemon(
            "mesh-acquisition-transfer", self._server_scope,
            lambda _scope: self._server.serve_forever(poll_interval=0.1),
            thread_name="smoothcast-acq-transfer")
        if thread is None:
            self._server.server_close()
            raise RuntimeError("acquisition transfer runtime is closed")
        self._thread = thread

    def diagnostics(self) -> dict:
        """Local aggregate counters; no peer or content identifiers, no I/O."""
        with self._lock:
            result = {"active_transfers": self._active_transfers, "bytes_sent": self._bytes_sent}
        return {**result, **self._pacer.diagnostics()}

    def set_control_pressure(self, read: Callable[[], bool]) -> None:
        """Attach the current mesh owner's nonblocking observation reader."""
        self._control_pressure = read

    def register(self, job: str, path: Path, size: int) -> str:
        """Offer exactly this file for this job; returns the ticket token."""
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._tickets[job] = (token, Path(path), size, self._clock() + TICKET_SECONDS)
        return token

    def revoke(self, job: str) -> None:
        with self._lock:
            self._tickets.pop(job, None)

    def _ticket_current(self, job: str, token: str) -> bool:
        """Fence an admitted sender after explicit revocation or replacement.

        Expiry remains an admission rule: a large legitimate transfer may
        outlive its ticket's original admission window.
        """
        with self._lock:
            entry = self._tickets.get(job)
            return entry is not None and hmac.compare_digest(entry[0], token)

    def _lookup(self, job: str, token: str) -> tuple[Path, int] | None:
        with self._lock:
            entry = self._tickets.get(job)
        if entry is None or self._clock() > entry[3] or not hmac.compare_digest(entry[0], token):
            return None
        path, size = entry[1], entry[2]
        try:
            info = path.lstat()
        except OSError:
            return None
        if info.st_size != size or path.is_symlink():
            return None
        return path, size

    def close(self) -> None:
        self._closing.set()
        self._server.shutdown()
        self._server_scope.cancel()
        self._server.server_close()
        self._thread.join(2)


class TransferHost:
    """Host side: ticket -> verified fetch -> enqueue exactly once -> deliver."""

    def __init__(self, coordinator: wire.HostCoordinator, directory: Path,
                 address_of: Callable[[str], str | None],
                 deliver: Callable[[str, Path], None], *,
                 fetcher: Callable[..., Path] = fetch) -> None:
        self.names: dict[str, str] = {}  # job -> sanitised display stem (optional, display only)
        self.coordinator, self.directory = coordinator, Path(directory)
        self._address_of, self._deliver, self._fetch = address_of, deliver, fetcher
        self._collect_lock = threading.Lock()
        self._collecting: set[str] = set()

    def collect(self, job_id: str, *, cancelled: Callable[[], bool] | None = None) -> str:
        """Return queued, not_ready, unavailable, failed or cancelled."""
        # Do not let two collectors publish or delete the same destination.
        # Hold only the admission lock here, never across network I/O.
        with self._collect_lock:
            if job_id in self._collecting:
                return "not_ready"
            self._collecting.add(job_id)
        try:
            return self._collect(job_id, cancelled)
        finally:
            with self._collect_lock:
                self._collecting.discard(job_id)

    def _collect(self, job_id: str, cancelled: Callable[[], bool] | None = None) -> str:
        if cancelled is not None and cancelled():
            return "cancelled"
        ledger = self.coordinator.ledger
        job = ledger.jobs.get(job_id)
        if (job is None or job.state != "transfer" or job.enqueued or job.ambiguous
                or job.node is None or not job.content_key):
            return "not_ready"
        # Job is mutable across network I/O: pin the actual verified assignment.
        node, generation, content_key = job.node, job.generation, job.content_key
        host = self._address_of(node)
        if not host:
            return "unavailable"
        try:
            reply = self.coordinator._send(node, wire.build("ticket", job=job_id, gen=generation))
        except Exception:  # noqa: BLE001 - worker unreachable: retry later, nothing queued
            return "unavailable"
        port, token, size, ext = (reply.get(k) if isinstance(reply, dict) else None
                                  for k in ("port", "token", "size", "ext"))
        if (not isinstance(reply, dict) or not reply.get("ok") or type(port) is not int
                or not isinstance(token, str) or not _TOKEN.fullmatch(token)
                or type(size) is not int or not 0 < size <= core.MAX_BYTES
                or ext not in MEDIA_EXTENSIONS):
            return "unavailable"
        if cancelled is not None and cancelled():
            return "cancelled"
        try:
            options = {} if cancelled is None else {"cancelled": cancelled}
            path = self._fetch(host, port, job_id, token,
                               self.directory / f"{job_id}-g{generation}{ext}",
                               expect_size=size, expect_sha=content_key, **options)
        except TransferCancelled:
            return "cancelled"
        except TransferError:
            return "failed"
        if cancelled is not None and cancelled():
            path.unlink(missing_ok=True)
            return "cancelled"
        try:
            first = ledger.enqueue_once(job_id, content_key, assignment=(node, generation))
        except core.LedgerError:
            path.unlink(missing_ok=True)
            return "failed"
        if not first:
            current = ledger.jobs.get(job_id)
            if current is None or not current.enqueued:
                path.unlink(missing_ok=True)
            return "not_ready"
        name = display_name(reply.get("name"))  # optional: old workers omit it
        if name:
            self.names[job_id] = name
        self._deliver(job_id, path)
        try:  # tell the worker it may revoke the ticket and free its copy; best effort
            self.coordinator._send(node, wire.build("cancel", job=job_id, gen=generation))
        except Exception:  # noqa: BLE001 - the ticket still expires on its own
            pass
        return "queued"
