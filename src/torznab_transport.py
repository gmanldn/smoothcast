"""Local, explicitly enrolled Torznab transport; no arbitrary URL authority."""
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
import re
import select
import socket
import threading
import time
from urllib.parse import urlencode

import task_runtime
from torznab_caps import MEDIA_CATEGORIES


class RequestFailed(OSError):
    """Where a request stopped: ``connect``, ``request``, ``status`` or ``read``.

    Fixed words, the HTTP status and a numeric Retry-After only. The request target
    holds the key, so no text from the underlying error or the reply is carried.
    """

    def __init__(self, stage: str, status: int = 0, retry_after: int = 0):
        super().__init__("Local Torznab request failed")
        self.stage, self.status, self.retry_after = stage, status, retry_after


def _interrupt(wire):
    # HTTPConnection may relinquish its socket when Connection: close is
    # received. The response file still owns that wire until it is closed.
    try:
        wire.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _watch(wire, finished, aborted, cancelled, deadline, clock):
    """Interrupt buffered reads on cancellation as well as absolute expiry.

    As with the foreground checks, cancelled must be a prompt local predicate.
    The owner joins this watcher before closing the response or socket.
    """
    while not finished.is_set():
        remaining = deadline - clock()
        if remaining > 0 and finished.wait(min(0.1, remaining)):
            return
        try:
            stopped = clock() >= deadline or cancelled()
        except Exception:  # noqa: BLE001 - cancellation failure must fail closed
            stopped = True
        if stopped or clock() >= deadline:
            aborted.set()
            _interrupt(wire)
            return


def _media_list(value) -> bool:
    """A comma list of distinct reviewed media categories, nothing else."""
    parts = value.split(",") if isinstance(value, str) else []
    allowed = {str(number) for number in MEDIA_CATEGORIES}
    return bool(parts) and len(set(parts)) == len(parts) and set(parts) <= allowed


@dataclass(frozen=True)
class LocalEndpoint:
    service: str
    indexer: str
    port: int
    api_key: str = field(repr=False)

    def __post_init__(self):
        # "torznab" is any other app that publishes Torznab at /<name>/api on this
        # computer (NZBHydra2 and bitmagnet use /torznab/api). Some have no key.
        slug = isinstance(self.indexer, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", self.indexer)
        valid_id = (isinstance(self.indexer, str) and
                    ((self.service == "jackett" and slug and self.indexer != "all") or
                     (self.service == "torznab" and slug) or
                     (self.service == "prowlarr" and re.fullmatch(r"[1-9][0-9]{0,8}", self.indexer))))
        keyless = self.service == "torznab" and self.api_key == ""
        if (not valid_id or type(self.port) is not int or not 1024 <= self.port <= 65535
                or not isinstance(self.api_key, str)
                or not (keyless or re.fullmatch(r"[A-Za-z0-9]{16,128}", self.api_key))):
            raise ValueError("Invalid local Torznab enrollment")

    def _target(self, params):
        if params != {"t": "caps"}:
            if (not isinstance(params, dict) or set(params) - {"cat"} != {"t", "q", "limit", "offset"}
                    or ("cat" in params and not _media_list(params["cat"]))
                    or params["t"] != "search" or not isinstance(params["q"], str)
                    or not 3 <= len(params["q"]) <= 200 or not params["q"].isprintable()
                    or params["limit"] != "50" or params["offset"] not in ("0", "50", "100")):
                raise ValueError("Invalid Torznab request")
        path = (f"/api/v2.0/indexers/{self.indexer}/results/torznab/api"
                if self.service == "jackett" else f"/{self.indexer}/api")
        return path + "?" + urlencode({**params, **({"apikey": self.api_key} if self.api_key else {})})

    def fetch(self, params, max_bytes, cancelled, deadline, *, clock=time.monotonic,
              connection=HTTPConnection):
        """Read one bounded response; never follow redirects or returned URLs."""
        target = self._target(params)
        if type(max_bytes) is not int or not 1 <= max_bytes <= 512 * 1024:
            raise ValueError("Invalid Torznab response limit")

        finished, aborted = threading.Event(), threading.Event()

        def remaining():
            seconds = deadline - clock()
            if aborted.is_set() or cancelled() or seconds <= 0:
                raise TimeoutError("Torznab request expired")
            return min(2.0, seconds)

        conn = connection("127.0.0.1", self.port, timeout=remaining())
        watcher = response = None
        stage, status, retry_after = "connect", 0, 0
        try:
            conn.connect()
            stage = "request"
            wire = conn.sock
            if wire is not None:
                wire.settimeout(remaining())
                # Buffered HTTP reads can hide both deadline and revocation
                # checks until the peer finishes a protocol line.
                # A dedicated owned thread, never a pool slot: the guard must
                # run now. Runtime shutdown revokes the scope and interrupts.
                runtime = task_runtime.shared()
                watcher = runtime.spawn_daemon(
                    "torznab-watch", runtime.scope(), thread_name="sc-torznab-watch",
                    fn=lambda scope: _watch(wire, finished, aborted,
                                            lambda: scope.revoked or cancelled(), deadline, clock))
                if watcher is None:
                    raise OSError("Torznab watcher refused")
            conn.request("GET", target, headers={"Accept": "application/xml", "Connection": "close"})
            if conn.sock is not None:
                # An indexer app relays a live search before it answers, often for
                # several seconds. Wait for the first line up to the caller's
                # deadline; the watcher still enforces that deadline and revocation.
                remaining()
                conn.sock.settimeout(min(120.0, max(0.05, deadline - clock())))
            # shutdown() does not wake a blocked recv on Windows, so poll for the
            # first reply bytes and check cancellation here as well.
            if isinstance(wire, socket.socket):
                while not select.select([wire], [], [], 0.1)[0]:
                    remaining()
            response = conn.getresponse()
            if response.status != 200:
                stage, status = "status", response.status
                wait = response.getheader("Retry-After") if status in (429, 503) else None
                if wait and re.fullmatch(r"[0-9]{1,6}", wait):
                    retry_after = int(wait)
                raise OSError("Torznab response refused")
            stage = "read"
            declared = response.getheader("Content-Length")
            if declared is not None and (not re.fullmatch(r"[0-9]{1,12}", declared)
                                         or int(declared) > max_bytes):
                raise OSError("Torznab response exceeds limit")
            chunks = bytearray()
            while True:
                timeout = remaining()
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                block = response.read1(min(16384, max_bytes + 1 - len(chunks)))
                if not block:
                    break
                chunks.extend(block)
                if len(chunks) > max_bytes:
                    raise OSError("Torznab response exceeds limit")
            remaining()
            if declared is not None and len(chunks) != int(declared):
                raise OSError("Incomplete Torznab response")
            return bytes(chunks)
        except (OSError, HTTPException, ValueError):
            # The request target contains credentials; never propagate underlying details.
            raise RequestFailed(stage, status, retry_after) from None
        finally:
            finished.set()
            if watcher is not None:
                watcher.join()
            try:
                if response is not None:
                    response.close()
            finally:
                conn.close()
