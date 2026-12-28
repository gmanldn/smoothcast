"""A client that vanishes must free its room-event stream slot promptly.

A phone that sleeps, reloads or loses Wi-Fi leaves a half-dead SSE connection. The
slot used to be released only when the next heartbeat write failed (up to
EVENT_PING_SECONDS), so an immediate reconnect was refused with 429.
"""
from __future__ import annotations

from pathlib import Path
import socket
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import portal
from test_portal import PortalRig, login


def open_stream(rig, cookie):
    sock = socket.create_connection(("127.0.0.1", rig.port), timeout=5)
    sock.sendall((f"GET /api/events HTTP/1.1\r\nHost: {rig.host}\r\nCookie: {cookie}\r\n"
                  "Accept: text/event-stream\r\n\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:  # byte-wise: leave the first event frame unread
        chunk = sock.recv(1)
        if not chunk:
            break
        head += chunk
    return sock, head.split(b"\r\n", 1)[0]


def wait_for_admission(rig, cookie, seconds=15.0):
    # An upper bound on a condition, not a latency claim: a 1 s bound failed on a loaded host
    # although the slot was released, while a held slot still fails here once the bound passes.
    deadline = time.monotonic() + seconds
    while True:
        sock, status = open_stream(rig, cookie)
        if b" 200" in status or time.monotonic() > deadline:
            return sock, status
        sock.close()
        time.sleep(0.05)


def _frame_is_pending(sock, seconds=15.0):
    """True once a whole event frame waits unread in the socket (MSG_PEEK consumes nothing)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if b"\n\n" in sock.recv(65536, socket.MSG_PEEK | socket.MSG_DONTWAIT):
                return True
        except BlockingIOError:
            pass
        time.sleep(0.01)
    return False


@pytest.mark.parametrize("drain_first", [False, True], ids=["reset", "orderly-fin"])
def test_streams_of_a_vanished_client_are_released_within_a_deadline(drain_first):
    rig = PortalRig()
    try:
        status, _, cookie = login(rig, name="Sam")
        assert status == 200
        dead = []
        for _ in range(portal.EVENT_STREAMS_PER_PARTICIPANT):
            sock, status = open_stream(rig, cookie)
            assert b" 200" in status, status
            dead.append(sock)
        for sock in dead:  # each stream has written its first frame; peek so it stays unread
            assert _frame_is_pending(sock), "a stream never wrote its first frame"
        for sock in dead:
            if drain_first:  # everything read: closing sends a plain FIN, not a reset
                sock.settimeout(0.2)
                try:
                    sock.recv(65536)
                except socket.timeout:
                    pass
            sock.close()  # the browser went away
        sock, status = wait_for_admission(rig, cookie)
        try:
            assert b" 200" in status, f"slot still held after the client left: {status!r}"
        finally:
            sock.close()
    finally:
        rig.close()


def test_a_live_stream_over_the_per_participant_cap_is_still_refused():
    rig = PortalRig()
    try:
        status, _, cookie = login(rig, name="Sam")
        assert status == 200
        live = []
        for _ in range(portal.EVENT_STREAMS_PER_PARTICIPANT):
            sock, status = open_stream(rig, cookie)
            assert b" 200" in status, status
            live.append(sock)
        time.sleep(0.8)  # long enough for every stream to run its liveness check
        sock, status = open_stream(rig, cookie)
        live.append(sock)
        assert b" 429" in status, status
    finally:
        for sock in live:
            sock.close()
        rig.close()


def _read_until(sock, marker, seconds):
    """Everything received until `marker` shows up; None when the stream ends or time runs out."""
    deadline = time.monotonic() + seconds
    data = b""
    while marker not in data:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        sock.settimeout(left)
        try:
            chunk = sock.recv(65536)
        except (socket.timeout, ConnectionError):
            return None
        if not chunk:
            return None
        data += chunk
    return data


def test_stray_bytes_from_a_live_client_do_not_end_its_stream(monkeypatch):
    monkeypatch.setattr(portal, "EVENT_RESEND_SECONDS", 0.3)  # a state frame every ~0.3 s
    rig = PortalRig()
    try:
        status, _, cookie = login(rig, name="Sam")
        assert status == 200
        sock, status = open_stream(rig, cookie)
        assert b" 200" in status
        assert _read_until(sock, b"event: state", 10) is not None  # the stream is delivering
        sock.sendall(b"junk the stream never asked for")
        time.sleep(0.6)  # several server ticks with the stray bytes pending
        # A stream that treated readable data as a gone client would have ended by now; a
        # healthy one still delivers a frame produced after the junk was sent.
        assert _read_until(sock, b"event: state", 10) is not None, \
            "the stream stopped delivering after the client sent extra bytes"
        sock.close()
    finally:
        rig.close()


def _wait_until(predicate, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _first_event_id(sock):
    data = _read_until(sock, b"\n\n", 10)
    assert data is not None
    for line in data.decode("utf-8", "replace").splitlines():
        if line.startswith("id: "):
            return line[4:]
    raise AssertionError(f"no event id in {data!r}")


def test_a_session_expiring_mid_stream_ends_the_stream_and_frees_its_slot():
    offset = [0.0]
    rig = PortalRig(clock=lambda: time.monotonic() + offset[0])
    try:
        status, _, cookie = login(rig, name="Sam")
        assert status == 200
        sock, status = open_stream(rig, cookie)
        assert b" 200" in status
        assert _read_until(sock, b"event: state", 10) is not None
        assert sum(rig.server._event_streams.values()) == 1
        offset[0] += portal.SESSION_SECONDS + 1  # the cookie expires while the stream is open
        sock.settimeout(10)
        ended = False
        try:
            while sock.recv(65536):
                pass
            ended = True
        except ConnectionError:
            ended = True
        assert ended, "an expired session kept its event stream open"
        assert _wait_until(lambda: not rig.server._event_streams), rig.server._event_streams
        reopened, status = open_stream(rig, cookie)  # the dead cookie is refused, not admitted
        assert b" 401" in status or b" 403" in status, status
        reopened.close()
        sock.close()
    finally:
        rig.close()


def test_reconnect_with_last_event_id_while_the_old_stream_drains():
    rig = PortalRig()
    try:
        status, _, cookie = login(rig, name="Sam")
        assert status == 200
        old, status = open_stream(rig, cookie)
        assert b" 200" in status
        last_id = _first_event_id(old)
        # The phone reconnects at once; the old connection is still open server-side.
        new = socket.create_connection(("127.0.0.1", rig.port), timeout=5)
        new.sendall((f"GET /api/events HTTP/1.1\r\nHost: {rig.host}\r\nCookie: {cookie}\r\n"
                     f"Last-Event-ID: {last_id}\r\nAccept: text/event-stream\r\n\r\n").encode())
        assert _read_until(new, b"event: state", 10) is not None  # resumed and delivering
        assert sum(rig.server._event_streams.values()) == 2
        # The old stream is abandoned; only its own slot is released, the new one keeps its.
        old.close()
        assert _wait_until(lambda: sum(rig.server._event_streams.values()) == 1)
        assert _read_until(new, b"never-appears", 0.6) is None  # still open, not ended
        new.sendall(b"")
        new.close()
        assert _wait_until(lambda: not rig.server._event_streams)
    finally:
        rig.close()
