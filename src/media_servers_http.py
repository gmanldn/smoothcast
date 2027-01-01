"""Shapes and the one HTTP client for a media server the home already runs (#493).

Every request goes to the address the host typed and nowhere else: plain HTTP to a private or
loopback address, resolved once, checked, then connected to by that checked address. A redirect
is an answer we refuse, not an address we follow. Tokens travel only in headers.
"""
from __future__ import annotations

import http.client
import io
import json
import re
import socket
import time
from dataclasses import dataclass, field
from typing import Any, NoReturn
from urllib.parse import urlencode, urlsplit

import egress

TIMEOUT = 4.0                                   # for the whole exchange, not per read
CONNECT_TIMEOUT = 2.0                           # a server that is off must not hold a worker
MAX_JSON = 2 * 1024 * 1024
MAX_IMAGE = 1024 * 1024
ID = re.compile(r"[0-9A-Za-z-]{1,64}")
_RANGE = re.compile(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18})")
_CONTAINERS = {"mp4": ".mp4", "m4v": ".mp4", "mov": ".mov", "mkv": ".mkv", "matroska": ".mkv", "webm": ".webm",
               "avi": ".avi", "ts": ".ts", "mpegts": ".ts", "m2ts": ".ts", "wmv": ".wmv", "asf": ".wmv",
               "flv": ".flv", "mpg": ".mpg", "mpeg": ".mpg", "vob": ".mpg", "3gp": ".3gp", "ogv": ".ogv", "ogg": ".ogv"}
_IMAGES = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))


class ServerError(Exception):
    """A refusal or fault, in words a guest may read. ``down`` means nothing answered."""

    def __init__(self, message: str, *, status: int = 502, down: bool = False) -> None:
        super().__init__(message)
        self.message, self.status, self.down = message, status, down


@dataclass(frozen=True)
class Server:
    """One saved connection. Guests only ever see ``id``, ``name`` and ``kind``."""
    id: str
    kind: str                                   # jellyfin, emby or plex
    name: str
    base: str                                   # http://host:port, plus the path it is served under
    user: str
    device: str                                 # how that server knows this SmoothCast
    token: str = field(repr=False)


@dataclass(frozen=True)
class Film:
    id: str
    kind: str                                   # film, episode or show
    title: str
    year: int | None = None
    duration: float = 0.0
    position: float = 0.0                       # where the signed-in person stopped; 0 is the start
    played: bool = False
    show: str = ""
    season: int | None = None
    episode: int | None = None
    poster: bool = False


@dataclass(frozen=True)
class Player:
    """An app signed in to that server which accepts its remote control."""
    id: str
    name: str
    app: str
    film: str = ""                              # what it plays now
    title: str = ""
    show: str = ""
    position: float = 0.0
    duration: float = 0.0
    paused: bool = False


@dataclass(frozen=True)
class Words:
    """One subtitle track the server can hand over as text."""
    number: int
    language: str
    title: str
    default: bool = False
    forced: bool = False
    hearing: bool = False
    form: str = "subrip"                        # or ass, webvtt


@dataclass(frozen=True)
class Copy:
    """The film's own file on that server, as far as playing it needs to know."""
    film: Film
    part: str                                   # what the server calls this file
    suffix: str                                 # ".mkv"
    words: tuple[Words, ...] = ()


_WEB_PAGE = re.compile(r"(?<=[^/])/web(/.*)?$", re.DOTALL)


def address(typed: object, port: int) -> str:
    """``http://host:port/path`` from what the host typed; *port* when only a name was given."""
    text = typed.strip().rstrip("/") if isinstance(typed, str) else ""
    text = _WEB_PAGE.sub("", text)              # copied from the browser, with the server's own web page open
    if not text or len(text) > 200 or not text.isascii() or any(c.isspace() or c in "\\?#@" for c in text):
        raise ServerError("Type the server's address, for example 192.168.1.20:8096.", status=400)
    if text.lower().startswith("https://"):
        raise ServerError("Only http:// addresses on your home network work here. "
                          "Use the server's local address, for example 192.168.1.20:8096.", status=400)
    bare = "://" not in text
    try:
        parts = urlsplit("http://" + text if bare else text)
        given = parts.port
    except ValueError:
        parts, given = None, None
    if parts is None or parts.scheme.lower() != "http" or not parts.hostname:
        raise ServerError("That address could not be read. Try one like 192.168.1.20:8096.", status=400)
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"http://{host}:{given or (port if bare else 80)}{parts.path}"


def call(base: str, method: str, path: str, query: dict[str, Any] | None = None, *,
         headers: dict[str, str] | None = None, body: dict | None = None,
         limit: int = MAX_JSON, timeout: float = TIMEOUT) -> bytes:
    """One bounded exchange with the server at *base*; its body, or a ServerError."""
    return _exchange(base, method, path, query, headers, body, limit, timeout)[1]


def piece(base: str, path: str, query: dict[str, Any], first: int, count: int, *,
          headers: dict[str, str], timeout: float) -> tuple[bytes, int]:
    """*count* bytes of a file from *first*, and the whole file's size. Nothing else is accepted as the answer."""
    wanted = {**headers, "Accept": "*/*", "Range": f"bytes={first}-{first + count - 1}"}
    told, data = _exchange(base, "GET", path, query, wanted, None, count, timeout)
    found = _RANGE.fullmatch(told or "")
    if found is None or int(found[1]) != first or int(found[2]) - first + 1 != len(data):
        raise ServerError("That server did not send the part of the film that was asked for.")
    return data, int(found[3])


class _Until(io.RawIOBase):
    """What a connection still sends before *end*, however slowly it comes."""

    def __init__(self, sock: socket.socket, end: float) -> None:
        self._sock, self._raw, self._end = sock, sock.makefile("rb", buffering=0), end

    def makefile(self, _mode: str) -> io.BufferedReader:
        return io.BufferedReader(self)

    def readable(self) -> bool:
        return True

    def readinto(self, into: Any) -> int | None:
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        self._sock.settimeout(left)
        return self._raw.readinto(into)

    def close(self) -> None:
        self._raw.close()
        super().close()


def _exchange(base: str, method: str, path: str, query: dict[str, Any] | None, headers: dict[str, str] | None,
              body: dict | None, limit: int, timeout: float) -> tuple[str | None, bytes]:
    """The answer's ``Content-Range`` and body."""
    end = time.monotonic() + timeout
    url = base + path + ("?" + urlencode(query) if query else "")
    try:
        target = egress.check_url(url, schemes=("http",), allow_lan=True, allow_loopback=True,
                                  allow_public=False, resolver=socket.getaddrinfo)
    except egress.EgressDenied as exc:
        if str(exc) == "name did not resolve":
            raise ServerError("That server's name was not found on your network.", down=True) from None
        raise ServerError("That address is not on your home network.", status=400) from None
    parts, conn, response = urlsplit(url), _connect(target, end), None
    try:
        conn.request(method, parts.path + ("?" + parts.query if parts.query else ""),
                     body=None if body is None else json.dumps(body).encode(),
                     headers={"Accept": "application/json", "Accept-Encoding": "identity", **(headers or {}),
                              "Host": parts.netloc, "Connection": "close",
                              **({"Content-Type": "application/json"} if body is not None else {})})
        # A time limit on the socket alone counts per read, so a slow answer could go on for ever.
        conn.response_class = lambda sock, **how: http.client.HTTPResponse(  # type: ignore[assignment]
            _Until(sock, end), **how)  # type: ignore[arg-type]
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            _refused(response.status)
        data = bytearray()
        while block := response.read1(min(65536, limit + 1 - len(data))):
            data += block
            if len(data) > limit:
                raise ServerError("That server's answer was too large.")
            if time.monotonic() > end:
                raise TimeoutError
        if response.length:                     # read1 ends quietly when the connection is cut
            raise ServerError("That server stopped in the middle of its answer.", down=True)
        return response.getheader("Content-Range"), bytes(data)
    except (OSError, http.client.HTTPException):
        raise ServerError("That server is not answering. Check that it is on.", down=True) from None
    finally:
        if response is not None:
            response.close()
        conn.close()


def _connect(target: egress.Target, end: float) -> http.client.HTTPConnection:
    """Open to one of the checked addresses: a name often has an IPv6 one the server does not listen on."""
    for address in dict.fromkeys(target.addresses):
        left = end - time.monotonic()
        if left <= 0:
            break
        conn = http.client.HTTPConnection(address, target.port, timeout=min(CONNECT_TIMEOUT, left))
        try:
            conn.connect()
            return conn
        except OSError:
            conn.close()
    raise ServerError("That server is not answering. Check that it is on.", down=True)


def _refused(status: int) -> NoReturn:
    if status in (401, 403):
        raise ServerError("That server no longer accepts this sign-in. The host can sign in again in Settings.", status=403)
    if status == 404:
        raise ServerError("That server does not have this any more.", status=404)
    if 300 <= status < 400:
        raise ServerError("That server answered with another address. Type its final address instead.")
    raise ServerError("That server could not do this right now.")


def call_json(base: str, method: str, path: str, query: dict[str, Any] | None = None, **options: Any) -> Any:
    raw = call(base, method, path, query, **options)
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise ServerError("That address answered, but not as a media server does.") from None


def image(data: bytes) -> tuple[bytes, str]:
    """The picture with the type its own bytes show, never the one the server claims."""
    for magic, mime in _IMAGES:
        if data.startswith(magic):
            return data, mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp"
    raise ServerError("There is no picture for this film.", status=404)


def film_id(value: object) -> str:
    """An id that is safe to place in a request that carries the host's sign-in."""
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ServerError("That film is not valid.", status=400)
    return value


def text(value: object, limit: int = 200) -> str:
    """One printable line out of a server's answer."""
    return "".join(c if c.isprintable() else " " for c in value).strip()[:limit] if isinstance(value, str) else ""


def suffix(container: str) -> str:
    """The file ending for what a server calls a container; "" when the room cannot read it."""
    return next((_CONTAINERS[name] for name in container.lower().split(",") if name in _CONTAINERS), "")


def number(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 100_000 else None
