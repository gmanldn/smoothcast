"""Read-only, fixed-origin catalogue JSON transport, independent of download isolation.

No arbitrary destinations, redirects, proxy environment, credentials, cookies,
subprocesses or media payloads. DNS results are checked and pinned before TLS
with the original hostname. Caller owns worker admission and cancellation.
"""
from __future__ import annotations

from collections import OrderedDict
import http.client
import json
import re
import socket
import ssl
import time
import threading

from catalogue_routes import endpoint, shareable_response
from link_egress import resolve_public
import tls_trust

MAX_BYTES = 512 * 1024
USER_AGENT = "SmoothCast/2 (https://github.com/gmanldn/smoothcast)"


def _remaining(deadline, cancelled):
    if cancelled():
        raise TimeoutError("catalogue request cancelled")
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("catalogue deadline expired")
    return min(seconds, 3.0)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, deadline, cancelled):
        super().__init__(host, port=443, timeout=_remaining(deadline, cancelled),
                         context=tls_trust.default_context())
        self.deadline, self.cancelled = deadline, cancelled

    def connect(self):
        # No second DNS lookup, even for a mixed public/private DNS answer.
        targets = resolve_public(self.host, 443)
        for family, address in targets[:8]:
            timeout = _remaining(self.deadline, self.cancelled)
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.settimeout(timeout)
                sock.connect((address, 443))
                sock.settimeout(_remaining(self.deadline, self.cancelled))
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except ssl.SSLError:
                sock.close()
                raise
            except OSError:
                sock.close()
        raise OSError("catalogue connection unavailable")


def fetch_json(url, cancelled, deadline):
    host, target = endpoint(url)
    connection = _PinnedHTTPS(host, deadline, cancelled)
    try:
        connection.connect()
        sock = connection.sock
        sock.settimeout(_remaining(deadline, cancelled))
        connection.request("GET", target, headers={
            "Accept": "application/json", "Accept-Encoding": "identity",
            "User-Agent": USER_AGENT, "Connection": "close",
        })
        response = connection.getresponse()
        with response:
            if response.status != 200:
                raise OSError("catalogue HTTP failure")
            encoding = response.getheader("Content-Encoding", "identity")
            if encoding.lower() != "identity":
                raise ValueError("unexpected catalogue compression")
            length = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            if transfer is not None and (transfer.strip().lower() != "chunked" or length is not None):
                raise ValueError("invalid catalogue transfer framing")
            if length is not None and (not re.fullmatch(r"\d{1,10}", length)
                                       or int(length) > MAX_BYTES):
                raise ValueError("catalogue response too large")
            data = bytearray()
            # #8802: a reply with a Content-Length closes its socket once read.
            drained = getattr(response, "isclosed", lambda: False)
            while not drained():
                sock.settimeout(_remaining(deadline, cancelled))
                block = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                if len(data) > MAX_BYTES:
                    raise ValueError("catalogue response too large")
            _remaining(deadline, cancelled)
            # read1() can silently close at premature EOF, unlike read().
            # Valid-looking JSON is not evidence of a complete HTTP message.
            if length is not None and len(data) != int(length):
                raise OSError("incomplete catalogue response")
            try:
                return json.loads(data)
            except RecursionError as exc:
                raise ValueError("catalogue JSON nesting too deep") from exc
    except http.client.HTTPException as exc:
        raise OSError("invalid catalogue response") from exc
    finally:
        connection.close()


class _SharedCatalogue:
    """Small process-local cache of responses, not of accepted media identities."""

    def __init__(self):
        self._condition = threading.Condition()
        self._cache = OrderedDict()
        self._active = set()

    def get(self, url, cancelled, deadline, fetch):
        # Separate transport implementations; never reuse an isolated-launcher result.
        key = (url, fetch)
        with self._condition:
            while True:
                _remaining(deadline, cancelled)
                hit = self._cache.get(key)
                if hit is not None:
                    expires, raw = hit
                    if time.monotonic() < expires:
                        self._cache.move_to_end(key)
                        break
                    del self._cache[key]
                if key not in self._active:
                    if len(self._active) >= 16:
                        raise TimeoutError("catalogue sharing capacity exhausted")
                    self._active.add(key)
                    raw = None
                    break
                self._condition.wait(min(0.05, _remaining(deadline, cancelled)))
        if raw is not None:
            result = json.loads(raw)  # independently owned mutable data for each consumer
            _remaining(deadline, cancelled)
            return result
        try:
            result = fetch(url, cancelled, deadline)
            _remaining(deadline, cancelled)
            if shareable_response(url, result):
                try:
                    raw = json.dumps(result, separators=(",", ":")).encode("utf-8")
                except (ValueError, TypeError, RecursionError):
                    # Optional sharing must not destroy the original result.
                    return result
                if len(raw) <= MAX_BYTES:
                    with self._condition:
                        self._cache[key] = (time.monotonic() + 15.0, raw)
                        self._cache.move_to_end(key)
                        while len(self._cache) > 16:
                            self._cache.popitem(last=False)
            return result
        finally:
            with self._condition:
                self._active.discard(key)
                self._condition.notify_all()


_SHARED_CATALOGUE = _SharedCatalogue()


def shared_json(url, cancelled, deadline):
    """Reuse recent fixed-origin evidence after the caller's consent checks.

    Exact endpoint validation and cancellation apply even on cache hits. Each
    consumer must still independently qualify identity, runtime and artwork.
    """
    endpoint(url)
    return _SHARED_CATALOGUE.get(url, cancelled, deadline, fetch_json)
