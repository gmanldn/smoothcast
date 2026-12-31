"""HTTP layer for TV and phone apps that speak the Jellyfin API (job: free Plex, #435/#493).

Its own listener, never the room's: these apps have no cookie or CSRF token, they send an
``Authorization`` header or an ``api_key`` query value. Handlers are plain functions
``handler(service, request) -> Response`` registered on a ``Router``; matching ignores case
and the old ``/emby`` and ``/mediabrowser`` prefixes, as the real server does. Written from the
published OpenAPI description and recorded traffic, never from Jellyfin's source.
"""
from __future__ import annotations

import gzip
import ipaddress
import json
import re
import socket
import sys
import threading
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from io import BufferedIOBase
from pathlib import Path
from typing import Any

import error_log
from http_listener import ThreadingHTTPServer

MAX_BODY = 1024 * 1024
MAX_CONNECTIONS = 128
IDLE_SECONDS = 75.0
COPY_BYTES = 256 * 1024
PREFIXES = ("/emby/", "/mediabrowser/")
_AUTH_PAIR = re.compile(r'(\w+)=(?:"([^"]*)"|([^",]*))')    # Kodi's app writes its values without quotes
_HOSTNAME = re.compile(r"[a-z0-9-]{1,63}(\.(local|lan|home|home\.arpa|internal))?")


class HttpError(Exception):
    """An expected refusal: becomes a plain status with a short message."""

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Request:
    method: str
    path: str                                   # as sent, without the query
    query: dict[str, list[str]]                 # keys lower-cased
    headers: dict[str, str]                     # keys lower-cased
    body: bytes
    client: str                                 # peer address of the accepted socket
    host: str = ""                              # the Host header the app used
    args: dict[str, str] = field(default_factory=dict)   # {name} parts of the route
    session: Any = None                         # tv_apps_auth.Session once signed in

    def q(self, name: str, default: str = "") -> str:
        values = self.query.get(name.lower())
        return values[0] if values else default

    def q_list(self, name: str) -> list[str]:
        """Comma-separated and repeated forms are both in use."""
        return [part.strip() for value in self.query.get(name.lower(), ())
                for part in re.split(r"[,|]", value) if part.strip()]

    def q_int(self, name: str, default: int | None = None) -> int | None:
        try:
            return int(self.q(name))
        except ValueError:
            return default

    def q_bool(self, name: str, default: bool | None = None) -> bool | None:
        value = self.q(name).lower()
        return True if value in ("true", "1") else False if value in ("false", "0") else default

    def json(self) -> dict:
        if not self.body:
            return {}
        try:
            value = json.loads(self.body)
        except (ValueError, RecursionError):
            raise HttpError(400, "The request is not valid JSON") from None
        return value if isinstance(value, dict) else {}

    def app(self) -> dict[str, str]:
        """Client, Device, DeviceId, Version and Token from the MediaBrowser authorization header."""
        raw = self.headers.get("authorization", "")
        if not raw.lower().startswith(("mediabrowser", "emby")):
            raw = self.headers.get("x-emby-authorization", "")
        found = {k.lower(): urllib.parse.unquote_plus(quoted or plain.strip())[:256]
                 for k, quoted, plain in _AUTH_PAIR.findall(raw[:4096])}
        token = (found.get("token") or self.headers.get("x-emby-token")
                 or self.headers.get("x-mediabrowser-token") or self.q("api_key") or self.q("apikey"))
        return {"client": found.get("client", ""), "device": found.get("device", ""),
                "deviceid": found.get("deviceid", "") or self.q("deviceid"),
                "version": found.get("version", ""), "token": token}


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    file: Path | None = None                    # sent with Range support
    chunks: Iterable[bytes] | None = None       # sent chunked; closed when the client leaves
    upgrade: Callable[[socket.socket, BufferedIOBase], None] | None = None  # owns the socket after headers


def reply(value: Any, status: int = 200) -> Response:
    return Response(status, json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(),
                    "application/json; charset=utf-8")


def empty(status: int = 204) -> Response:
    return Response(status)


Handler = Callable[[Any, Request], Response]


class Router:
    """Case-insensitive templates such as ``/Items/{id}/PlaybackInfo``; literal beats variable."""

    def __init__(self) -> None:
        self._routes: list[tuple[str, tuple[str, ...], Handler, bool]] = []

    def add(self, method: str, template: str, handler: Handler, *, auth: bool = True) -> None:
        self._routes.append((method, tuple(template.strip("/").split("/")), handler, auth))

    def route(self, method: str, *templates: str, auth: bool = True) -> Callable[[Handler], Handler]:
        def register(handler: Handler) -> Handler:
            for template in templates:
                self.add(method, template, handler, auth=auth)
            return handler
        return register

    def match(self, method: str, path: str) -> tuple[Handler, dict[str, str], bool] | None:
        low = path.lower()
        for prefix in PREFIXES:
            if low.startswith(prefix):
                path = path[len(prefix) - 1:]
                break
        parts = path.strip("/").split("/")
        best: tuple[tuple[int, ...], Handler, dict[str, str], bool] | None = None
        for verb, template, handler, auth in self._routes:
            if verb != method or len(template) != len(parts):
                continue
            args = _fit(template, parts)
            if args is None:
                continue
            rank = tuple(0 if "{" not in piece else 1 for piece in template)
            if best is None or rank < best[0]:
                best = (rank, handler, args, auth)
        return None if best is None else best[1:]


def _fit(template: tuple[str, ...], parts: list[str]) -> dict[str, str] | None:
    args: dict[str, str] = {}
    for want, have in zip(template, parts):
        if "{" not in want:
            if want.lower() != have.lower():
                return None
            continue
        # ``stream.{container}`` style pieces mix text and one variable.
        head, rest = want.split("{", 1)
        name, tail = rest.split("}", 1)
        if not have or not have.lower().startswith(head.lower()) or not have.lower().endswith(tail.lower()):
            return None
        value = have[len(head):len(have) - len(tail) if tail else None]
        if not value:
            return None
        args[name] = urllib.parse.unquote(value)
    return args


def host_allowed(header: str) -> bool:
    """Only an address or a home-network name: a public DNS name means a rebinding page."""
    host = urllib.parse.urlsplit("//" + header).hostname if header else None
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
        return address.is_loopback or address.is_private or address.is_link_local
    except ValueError:
        return bool(_HOSTNAME.fullmatch(host.lower()))


def origin_place(header: str) -> str:
    """Where a browser says a request comes from: ``home``, ``web`` or ``unknown``.

    No Origin means a native app or our own page. ``null`` and ``file:`` are what apps that carry
    their own copy of the web client send, but any website can produce ``null`` too.
    """
    if not header:
        return "home"
    split = urllib.parse.urlsplit(header)
    if split.scheme not in ("http", "https"):
        return "unknown"
    return "home" if host_allowed(split.netloc) else "web"


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """One ``bytes=`` range as (start, end inclusive); None to send everything; raises 416."""
    found = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*", header)
    if not found or not (found[1] or found[2]):
        return None
    if not found[1]:
        start, end = max(0, size - int(found[2])), size - 1
    else:
        start, end = int(found[1]), min(int(found[2]) if found[2] else size - 1, size - 1)
    if start > end or start >= size:
        raise HttpError(416)
    return start, end


class TvAppsServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = MAX_CONNECTIONS
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address: tuple[str, int], router: Router, service: Any) -> None:
        self.router, self.service = router, service
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, _Handler)

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:  # noqa: BLE001 - give the slot back, then re-raise
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address) -> None:
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return                                   # a TV that switched off mid-film is routine
        error_log.log_throttled("tv_apps.http", error_log.site_tag("other") + "TV app request failed",
                                code="runtime.background_job_failed")


class _Handler(BaseHTTPRequestHandler):
    server: TvAppsServer
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "SmoothCast", ""
    timeout = IDLE_SECONDS

    def log_message(self, format: str, *args: Any) -> None:
        """Request lines can hold a token, so they are never logged."""

    def _run(self) -> None:
        request: Request | None = None
        try:
            request = self._read()
            response = self._dispatch(request)
        except HttpError as exc:
            response = Response(exc.status, exc.message.encode(), "text/plain; charset=utf-8" if exc.message else "")
            if request is None:                      # the body may still be on the wire
                self.close_connection = True
        except (ConnectionError, TimeoutError):
            raise
        except Exception:  # noqa: BLE001 - one bad request must not end the app's connection
            error_log.log_throttled("tv_apps.handler", error_log.site_tag("other")
                                    + "TV app request handler failed", code="runtime.background_job_failed")
            response = Response(500)
        self._send(request, response)

    do_GET = do_POST = do_DELETE = do_HEAD = do_OPTIONS = _run

    def _read(self) -> Request:
        if not host_allowed(self.headers.get("Host", "")):
            raise HttpError(403, "Use this computer's home-network address")
        if origin_place(self.headers.get("Origin", "")) == "web":
            raise HttpError(403, "Websites cannot use this server")
        if self.headers.get("Transfer-Encoding"):
            raise HttpError(411)
        raw = self.headers.get("Content-Length") or "0"
        if not raw.isdigit():
            raise HttpError(400)
        if int(raw) > MAX_BODY:
            raise HttpError(413)
        split = urllib.parse.urlsplit(self.path)
        query: dict[str, list[str]] = {}
        try:
            for key, value in urllib.parse.parse_qsl(split.query, keep_blank_values=True, max_num_fields=256):
                query.setdefault(key.lower(), []).append(value)
        except ValueError:
            raise HttpError(400) from None
        return Request(self.command, re.sub(r"/{2,}", "/", split.path), query,
                       {k.lower(): v for k, v in self.headers.items()},
                       self.rfile.read(int(raw)) if int(raw) else b"",
                       self.client_address[0], self.headers.get("Host", ""))

    def _dispatch(self, request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(204, headers={
                "Access-Control-Allow-Methods": "GET, POST, DELETE, HEAD, OPTIONS",
                "Access-Control-Allow-Headers": self.headers.get("Access-Control-Request-Headers", "*"),
                "Access-Control-Max-Age": "86400"})
        found = self.server.router.match("GET" if request.method == "HEAD" else request.method, request.path)
        if found is None:
            raise HttpError(404)
        handler, request.args, auth = found
        request.session = self.server.service.auth.session(request)
        if auth and request.session is None:
            raise HttpError(401)
        return handler(self.server.service, request)

    def _send(self, request: Request | None, response: Response) -> None:
        method = request.method if request else self.command
        headers = {"Access-Control-Allow-Origin": "*",     # public websites were refused in _read
                   "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length",
                   "X-Content-Type-Options": "nosniff", **response.headers}
        if response.content_type:
            headers["Content-Type"] = response.content_type
        if response.upgrade is not None:
            self.send_response(response.status)
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.flush()
            self.close_connection = True
            response.upgrade(self.connection, self.rfile)
            return
        if response.file is not None:
            self._send_file(request, response, headers, method)
            return
        body = response.body
        if len(body) > 1024 and response.content_type.startswith("application/json") \
                and request and "gzip" in request.headers.get("accept-encoding", ""):
            body = gzip.compress(body, 1)
            headers["Content-Encoding"] = "gzip"
        self.send_response(response.status)
        for name, value in headers.items():
            self.send_header(name, value)
        if response.chunks is not None:
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._send_chunks(response.chunks, method)
            return
        if response.status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if method != "HEAD" and response.status != 204:
            self.wfile.write(body)

    def _send_chunks(self, chunks: Iterable[bytes], method: str) -> None:
        try:
            if method != "HEAD":
                for chunk in chunks:
                    if chunk:
                        self.wfile.write(b"%x\r\n%b\r\n" % (len(chunk), chunk))
                self.wfile.write(b"0\r\n\r\n")
        finally:
            close = getattr(chunks, "close", None)
            if close:
                close()

    def _send_file(self, request: Request | None, response: Response, headers: dict[str, str], method: str) -> None:
        assert response.file is not None
        try:
            source = response.file.open("rb")
        except OSError:
            self.send_error(404)
            return
        with source:
            size = source.seek(0, 2)
            try:
                span = parse_range(request.headers.get("range", "") if request else "", size)
            except HttpError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = span or (0, size - 1)
            self.send_response(206 if span else 200)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if span:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if method == "HEAD":
                return
            source.seek(start)
            left = end - start + 1
            while left > 0:
                block = source.read(min(COPY_BYTES, left))
                if not block:
                    self.close_connection = True     # the file shrank: never pretend it is complete
                    return
                self.wfile.write(block)
                left -= len(block)
