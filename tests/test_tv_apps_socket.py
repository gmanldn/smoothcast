"""TV apps: the live connection, over real loopback sockets."""
import json
import socket
import struct
import threading

import pytest
import tv_apps_client

import tv_apps_socket


@pytest.fixture
def pair():
    """The server's end under test and the raw far end, with a clock the test owns."""
    ours, theirs = socket.socketpair()
    theirs.settimeout(10)
    now = [0.0]
    link = tv_apps_socket.Socket(ours, ours.makefile("rb"), idle=0.05, clock=lambda: now[0])
    yield link, theirs, now
    ours.close()
    theirs.close()


@pytest.fixture
def house(tmp_path):
    made = tv_apps_client.House(tmp_path, {"Film": 600})
    yield made
    made.close()


def frame(*args, **kw):
    return tv_apps_client.Socket.frame(None, *args, **kw)


def read_all(link):
    return list(link.messages())


def test_whole_split_and_large_messages_arrive_with_pings_answered_in_between(pair):
    link, theirs, _ = pair
    big = "é" * 40_000
    theirs.sendall(frame(1, b"one") + frame(1, b"tw", final=False) + frame(9, b"hi") + frame(0, b"o")
                   + frame(1, big.encode()) + frame(8, struct.pack("!H", 1000)))
    assert read_all(link) == ["one", "two", big]
    assert theirs.recv(4) == b"\x8a\x02hi"                  # the pong
    assert theirs.recv(4) == b"\x88\x02\x03\xe8"            # and our half of the goodbye


@pytest.mark.parametrize(("sent", "code"), [
    (frame(1, b"x", masked=False), 1002), (frame(3, b"x"), 1002), (frame(0, b"x"), 1002),
    (frame(9, b"x", final=False), 1002), (b"\xf1" + frame(1, b"x")[1:], 1002), (frame(2, b"x"), 1003),
    (frame(1, b"\xff"), 1007), (frame(1, b"", final=False) + frame(1, b"x"), 1002),
    (struct.pack("!BBQ", 0x81, 0xff, tv_apps_socket.MAX_MESSAGE + 1), 1009)],
    ids=("unmasked", "unknown-kind", "stray-part", "split-ping", "extension-bits", "binary", "not-text",
         "new-inside-old", "too-large"))
def test_an_app_that_breaks_the_protocol_is_told_why_and_dropped(pair, sent, code):
    link, theirs, _ = pair
    theirs.sendall(sent)
    assert read_all(link) == []
    assert theirs.recv(4) == b"\x88\x02" + struct.pack("!H", code)
    assert theirs.recv(1) == b""
    assert link.send("late") is False


def test_fragments_cannot_grow_past_the_limit(pair):
    link, theirs, _ = pair
    half = b"x" * (tv_apps_socket.MAX_MESSAGE // 2 + 1)
    sender = threading.Thread(target=theirs.sendall, args=(frame(1, half, final=False) + frame(0, half),))
    sender.start()
    assert read_all(link) == []
    sender.join(10)
    assert theirs.recv(4)[2:] == struct.pack("!H", 1009)


def test_a_silent_app_is_asked_once_and_then_let_go(pair):
    link, theirs, now = pair
    ended = threading.Thread(target=read_all, args=(link,))
    ended.start()
    now[0] = 0.06
    assert theirs.recv(2) == b"\x89\x00"
    now[0] = 0.2
    ended.join(10)
    assert not ended.is_alive() and not link.open


def test_an_app_that_answers_every_ping_outlives_the_silence_limit():
    ours, theirs = socket.socketpair()
    theirs.settimeout(10)
    link, got = tv_apps_socket.Socket(ours, ours.makefile("rb"), idle=0.4), []
    reader = threading.Thread(target=lambda: got.extend(link.messages()))
    reader.start()
    for _ in range(3):                                      # longer in all than the two silences that end it
        assert theirs.recv(2) == b"\x89\x00"
        theirs.sendall(frame(10))
    theirs.sendall(frame(1, b"still here") + frame(8))
    reader.join(10)
    assert got == ["still here"]
    ours.close()
    theirs.close()


def test_a_frame_sent_together_with_the_request_is_not_lost(house):
    app = house.app()
    hello = frame(1, json.dumps({"MessageType": "KeepAlive"}).encode())
    link = tv_apps_client.Socket(house.port, f"/socket?ApiKey={app.token}", early=hello)
    assert link.hear("ForceKeepAlive")["Data"] == 60
    assert set(link.hear("KeepAlive")) == {"MessageId", "MessageType"}
    link.close()


def test_only_a_signed_in_app_and_a_real_upgrade_are_accepted(house):
    tv_apps_client.Socket(house.port, "/socket?api_key=nope", expect=401).close()
    assert house.app().call("GET", "/socket")[0] == 400
