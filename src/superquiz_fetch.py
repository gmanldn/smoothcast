"""Fixed-origin JSON fetch for SuperQuiz's public question sources (#9458).

The only way SuperQuiz reaches the internet. Deliberately narrow:
- HTTPS GET to a short allowlist of public trivia hosts, nothing else;
- every DNS answer must be a public address and the checked address is the one
  connected to (no second lookup), with the original name verified by TLS;
- no redirects, proxies, cookies, credentials or request body;
- bounded bytes and a caller-owned deadline, which also cuts off a reply that trickles in.

Under test nothing is fetched unless a transport is injected.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from link_egress import resolve_public
import tls_trust

HOSTS = frozenset({
    "opentdb.com", "the-trivia-api.com", "query.wikidata.org",
    "en.wikipedia.org", "openlibrary.org", "pokeapi.co",
})
MAX_BYTES = 768 * 1024
STEP_SECONDS = 4.0
USER_AGENT = "SmoothCast-SuperQuiz/2 (https://github.com/gmanldn/smoothcast)"


class FetchRefused(ValueError):
    """The URL is not one SuperQuiz may fetch; nothing was connected."""


def under_test() -> bool:
    return bool(os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1" or os.environ.get("PYTEST_CURRENT_TEST"))


def endpoint(url: object) -> tuple[str, str]:
    """``(host, request_target)`` for an allowed URL, else FetchRefused."""
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 or ord(c) > 126 for c in url):
        raise FetchRefused("invalid question source URL")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.fragment or parts.netloc not in HOSTS or not parts.path.startswith("/"):
        raise FetchRefused("question source not allowed")
    return parts.netloc, parts.path + (f"?{parts.query}" if parts.query else "")


def _left(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("question source deadline expired")
    return min(seconds, STEP_SECONDS)


class _Pinned(http.client.HTTPSConnection):
    def __init__(self, host: str, deadline: float) -> None:
        super().__init__(host, port=443, timeout=_left(deadline), context=tls_trust.default_context())
        self._deadline = deadline

    def connect(self) -> None:
        for family, address in resolve_public(self.host, 443)[:6]:
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.settimeout(_left(self._deadline))
                sock.connect((address, 443))
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except ssl.SSLError:
                sock.close()
                raise
            except OSError:
                sock.close()
        raise OSError("question source unreachable")


def _interrupt(sock: socket.socket) -> None:
    """Wake a blocked read. The per-read timeout restarts on every byte, so it cannot."""
    try:   # the plain socket call: SSLSocket.shutdown would drop TLS under the reading thread
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass


def fetch_json(url: str, deadline: float) -> object:
    """Parsed JSON from one allowed source, or an exception. Never follows a redirect."""
    host, target = endpoint(url)
    if under_test():
        raise OSError("no network under test")
    connection = _Pinned(host, deadline)
    watchdog = None
    try:
        connection.request("GET", target, headers={
            "Accept": "application/json", "Accept-Encoding": "identity",
            "User-Agent": USER_AGENT, "Connection": "close"})
        sock = connection.sock   # getresponse() lets go of it when the reply closes the connection
        watchdog = threading.Timer(max(0.0, deadline - time.monotonic()), _interrupt, (sock,))
        watchdog.daemon = True
        watchdog.start()
        response = connection.getresponse()
        with response:
            if response.status != 200:
                raise OSError(f"question source answered {response.status}")
            data = bytearray()
            while not response.isclosed():   # a reply read to its length closes the socket
                sock.settimeout(_left(deadline))
                block = response.read(min(65536, MAX_BYTES + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                if len(data) > MAX_BYTES:
                    raise ValueError("question source response too large")
        _left(deadline)   # a cut-off reply reads as a short one
        try:
            return json.loads(data.decode("utf-8", errors="replace"))
        except RecursionError as exc:
            raise ValueError("question source JSON nested too deeply") from exc
    except (OSError, http.client.HTTPException) as exc:
        _left(deadline)   # a reply cut off at the deadline is a timeout, whatever it broke
        if isinstance(exc, OSError):
            raise
        raise OSError("invalid question source response") from exc
    finally:
        if watchdog is not None:
            watchdog.cancel()
        connection.close()
