"""The live connection a TV app keeps open: the server half of RFC 6455, text messages only.

``accept`` turns a request into an upgrade; ``run(socket)`` then owns the request thread until the
app leaves. Any thread may ``send``. A TV that switched off is noticed two ways: a write that
cannot finish, and silence after a ping.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from io import BufferedIOBase

from tv_apps_http import HttpError, Request, Response

MAX_MESSAGE = 256 * 1024
IDLE_SECONDS = 60.0                             # silence before a ping; the same again ends it
WRITE_SECONDS = 5.0                             # also how often the reader wakes to look at the clock
TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10
_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"     # fixed by the RFC


class Refused(Exception):
    """The app broke the protocol; ``code`` is the RFC's close code."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class Socket:
    def __init__(self, connection: socket.socket, reader: BufferedIOBase, *,
                 idle: float = IDLE_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._connection, self._idle, self._clock = connection, idle, clock
        self._writing = threading.Lock()
        self._open = True
        # The HTTP reader may already hold the first frames; take them, then read the socket itself,
        # because a buffered reader cannot be used again after one time-out.
        connection.setblocking(False)
        self._buffer = bytearray(getattr(reader, "peek", lambda: b"")() or b"")
        connection.settimeout(min(WRITE_SECONDS, idle))

    @property
    def open(self) -> bool:
        return self._open

    def send(self, text: str) -> bool:
        """False once the app is gone. Bounded, so one stalled TV cannot hold up the others for long."""
        return self._write(TEXT, text.encode("utf-8", "replace"))

    def close(self, code: int = 1000) -> None:
        self._write(CLOSE, struct.pack("!H", code))
        self._drop()

    def messages(self) -> Iterator[str]:
        """Whole text messages until the app leaves, goes silent or breaks the protocol."""
        parts: list[bytes] = []
        try:
            while self._open:
                final, opcode, payload = self._frame()
                if opcode == PING:
                    self._write(PONG, payload)
                elif opcode == CLOSE:
                    self._write(CLOSE, payload[:2])
                    return
                elif opcode != PONG:
                    if (opcode == 0) != bool(parts):    # a stray continuation, or a new message inside one
                        raise Refused(1002)
                    if opcode == BINARY:
                        raise Refused(1003)
                    parts.append(payload)
                    if sum(map(len, parts)) > MAX_MESSAGE:
                        raise Refused(1009)
                    if final:
                        whole, parts = b"".join(parts), []
                        yield _text(whole)
        except Refused as exc:
            self._write(CLOSE, struct.pack("!H", exc.code))
        except OSError:
            pass                                        # the TV went away; routine
        finally:
            self._drop()

    # -- frames ----------------------------------------------------------
    def _frame(self) -> tuple[bool, int, bytes]:
        first, second = self._take(2)
        opcode, size = first & 15, second & 127
        if first & 0x70 or not second & 0x80 or opcode not in (0, TEXT, BINARY, CLOSE, PING, PONG):
            raise Refused(1002)
        if opcode >= CLOSE and (size > 125 or not first & 0x80):
            raise Refused(1002)
        if size == 126:
            size = struct.unpack("!H", self._take(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", self._take(8))[0]
        if size > MAX_MESSAGE:
            raise Refused(1009)
        mask, payload = self._take(4), self._take(size)
        key = int.from_bytes((mask * (size // 4 + 1))[:size], "big")
        return bool(first & 0x80), opcode, (int.from_bytes(payload, "big") ^ key).to_bytes(size, "big")

    def _take(self, count: int) -> bytes:
        heard, asked = self._clock(), False
        while len(self._buffer) < count:
            try:
                data = self._connection.recv(65536)
            except TimeoutError:
                quiet = self._clock() - heard
                if quiet >= 2 * self._idle:
                    raise
                if quiet >= self._idle and not asked:
                    asked = True
                    self._write(PING, b"")
                continue
            if not data:
                raise ConnectionResetError
            self._buffer += data
            heard, asked = self._clock(), False
        taken = bytes(self._buffer[:count])
        del self._buffer[:count]
        return taken

    def _write(self, opcode: int, payload: bytes) -> bool:
        size = len(payload)
        head = bytes((0x80 | opcode,)) + (bytes((size,)) if size < 126 else struct.pack("!BH", 126, size)
                                          if size < 65536 else struct.pack("!BQ", 127, size))
        with self._writing:
            if not self._open:
                return False
            try:
                self._connection.sendall(head + payload)
                return True
            except OSError:                             # half a frame may be out: nothing more can follow it
                self._drop()
                return False

    def _drop(self) -> None:
        self._open = False
        try:
            self._connection.shutdown(socket.SHUT_RDWR)     # wakes the reading thread
        except OSError:
            pass                                        # already gone


def _text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(1007) from None


def accept(request: Request, run: Callable[[Socket], None]) -> Response:
    """The 101 answer to an app's upgrade request; anything malformed is a 400."""
    key = request.headers.get("sec-websocket-key", "")
    try:
        valid = len(base64.b64decode(key, validate=True)) == 16
    except (binascii.Error, ValueError):
        valid = False
    if (not valid or request.headers.get("upgrade", "").lower() != "websocket"
            or "upgrade" not in request.headers.get("connection", "").lower()
            or request.headers.get("sec-websocket-version") != "13"):
        raise HttpError(400, "A WebSocket request was expected")
    answer = base64.b64encode(hashlib.sha1(key.encode() + _GUID, usedforsecurity=False).digest()).decode()
    return Response(101, headers={"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Accept": answer},
                    upgrade=lambda connection, reader: run(Socket(connection, reader)))
