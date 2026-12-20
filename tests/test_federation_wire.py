"""Hermetic federation wire tests; socket pairs never expose a listener."""
import json
import socket

import pytest

from federation_wire import (
    MAX_FRAME_BYTES, PeerIdentity, ServerReader, SnapshotRequest, WireError,
    pack_message, read_message,
)

PEER = PeerIdentity("a" * 32, "b" * 32, "c" * 32)
HELLO = {"type": "hello", "min": 1, "max": 1}
SNAPSHOT = {"type": "room.snapshot", "v": 1, "room_id": PEER.room_id,
            "site_id": PEER.site_id, "node_id": PEER.node_id, "operation_id": "d" * 32,
            "authority_epoch": 0, "payload": {}}


def frame(body):
    return len(body).to_bytes(4, "big") + body


def raw(message):
    return frame(json.dumps(message).encode())


class Fragmented:
    def __init__(self, data, clock=None):
        self.data = data
        self.timeouts = []
        self.clock = clock

    def settimeout(self, value):
        self.timeouts.append(value)

    def recv(self, size):
        if self.clock is not None:
            self.clock.now += 1
        chunk, self.data = self.data[:min(1, size)], self.data[min(1, size):]
        return chunk


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_real_socketpair_negotiates_and_reads_consecutive_frames():
    left, right = socket.socketpair()
    with left, right:
        right.sendall(pack_message(HELLO) + pack_message(SNAPSHOT) + pack_message(SNAPSHOT))
        reader = ServerReader(left, PEER)
        assert reader.negotiate() == 1
        expected = SnapshotRequest("d" * 32, 0)
        assert reader.snapshot() == expected
        assert reader.snapshot() == expected


def test_fragmented_frame_and_exact_length():
    stream = Fragmented(pack_message(HELLO) + pack_message(SNAPSHOT))
    assert read_message(stream) == HELLO
    assert read_message(stream) == SNAPSHOT
    assert not stream.data and all(0 < t <= 5 for t in stream.timeouts)


def test_one_deadline_covers_header_and_body():
    clock = Clock()
    stream = Fragmented(pack_message(HELLO), clock)
    with pytest.raises(WireError, match="frame deadline"):
        read_message(stream, clock=clock)
    assert stream.timeouts == [5, 4, 3, 2, 1]


@pytest.mark.parametrize("data", [b"", b"\x00\x00", (0).to_bytes(4, "big"),
                                  (MAX_FRAME_BYTES + 1).to_bytes(4, "big"),
                                  b"\x00\x00\x00\x10{}"])
def test_invalid_length_or_truncation(data):
    with pytest.raises(WireError):
        read_message(Fragmented(data))


@pytest.mark.parametrize("body", [b"\xff", b"[]", b"{}{}", b'{"type":"hello","min":1,"min":1,"max":1}',
                                  b'{"type":"hello","min":NaN,"max":1}',
                                  b'{"type":"hello","min":1.0,"max":1}',
                                  b"[" * 1500 + b"]" * 1500])
def test_bad_json_rejected_without_echo(body):
    with pytest.raises(WireError, match="invalid frame"):
        read_message(Fragmented(frame(body)))


@pytest.mark.parametrize("patch", [{"v": True}, {"v": 2}, {"authority_epoch": -1},
                                   {"authority_epoch": 1 << 63}, {"authority_epoch": True},
                                   {"operation_id": "D" * 32}, {"payload": {"url": "http://x"}},
                                   {"path": "/etc/passwd"}, {"type": "room.control"},
                                   {"node_id": []}])
def test_reject_unknown_operations_fields_and_invalid_values(patch):
    message = {**SNAPSHOT, **patch}
    with pytest.raises(WireError):
        read_message(Fragmented(raw(message)))
    with pytest.raises(WireError):
        pack_message(message)


@pytest.mark.parametrize("patch", [{"room_id": "e" * 32}, {"site_id": "e" * 32}, {"node_id": "e" * 32}])
def test_scope_mismatch_poison_reader(patch):
    stream = Fragmented(pack_message(HELLO) + raw({**SNAPSHOT, **patch}) + pack_message(SNAPSHOT))
    reader = ServerReader(stream, PEER)
    assert reader.negotiate() == 1
    with pytest.raises(WireError, match="invalid request scope"):
        reader.snapshot()
    with pytest.raises(WireError, match="invalid protocol state"):
        reader.snapshot()
    assert stream.data == pack_message(SNAPSHOT)


def test_negotiate_required_and_unsupported_version_is_terminal():
    reader = ServerReader(Fragmented(pack_message(SNAPSHOT)), PEER)
    with pytest.raises(WireError, match="invalid protocol state"):
        reader.snapshot()
    reader = ServerReader(Fragmented(raw({"type": "hello", "min": 2, "max": 3}) + pack_message(HELLO)), PEER)
    with pytest.raises(WireError, match="unsupported version"):
        reader.negotiate()
    with pytest.raises(WireError, match="invalid protocol state"):
        reader.negotiate()


def test_second_hello_is_not_a_request():
    reader = ServerReader(Fragmented(pack_message(HELLO) * 2), PEER)
    assert reader.negotiate() == 1
    with pytest.raises(WireError, match="invalid request scope"):
        reader.snapshot()


@pytest.mark.parametrize("patch", [{"min": True}, {"max": 0}, {"min": 2}, {"extra": "x"}])
def test_hello_schema_is_strict(patch):
    message = {**HELLO, **patch}
    with pytest.raises(WireError):
        read_message(Fragmented(raw(message)))


def test_channel_error_is_generic_and_terminal():
    class Broken(Fragmented):
        def recv(self, size):
            raise TimeoutError("remote private detail")

    reader = ServerReader(Broken(b""), PEER)
    with pytest.raises(WireError, match="^incomplete frame$"):
        reader.negotiate()
    with pytest.raises(WireError, match="invalid protocol state"):
        reader.negotiate()


def test_oversized_frame_refused_before_reading_body():
    body = json.dumps(HELLO).encode().ljust(MAX_FRAME_BYTES + 1, b" ")
    stream = Fragmented(frame(body))
    with pytest.raises(WireError, match="invalid frame length"):
        read_message(stream)
    assert stream.data == body
