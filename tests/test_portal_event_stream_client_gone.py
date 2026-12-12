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
    while b"\r\n" not in head:
        chunk = sock.recv(512)
        if not chunk:
            break
        head += chunk
    return sock, head.split(b"\r\n", 1)[0]


def wait_for_admission(rig, cookie, seconds=1.0):
    deadline = time.monotonic() + seconds
    while True:
        sock, status = open_stream(rig, cookie)
        if b" 200" in status or time.monotonic() > deadline:
            return sock, status
        sock.close()
        time.sleep(0.05)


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
        time.sleep(0.4)  # let each stream write its first frame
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


def test_stray_bytes_from_a_live_client_do_not_end_its_stream():
    rig = PortalRig()
    try:
        status, _, cookie = login(rig, name="Sam")
        assert status == 200
        sock, status = open_stream(rig, cookie)
        assert b" 200" in status
        sock.sendall(b"junk the stream never asked for")
        time.sleep(0.8)
        sock.settimeout(0.5)
        ended = False
        try:
            while sock.recv(65536):  # event frames are fine; a silent wait is fine
                pass
            ended = True  # an orderly close
        except socket.timeout:
            pass
        except ConnectionError:  # the server closed on unread bytes: also an ended stream
            ended = True
        assert not ended, "the stream was closed because the client sent extra bytes"
        sock.close()
    finally:
        rig.close()
