import json
import os
import socket
import stat
import sys

import pytest

from src import local_api, local_api_transport as transport

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets")


@pytest.fixture
def server(tmp_path):
    calls = []

    def handler(command, args):
        calls.append((command, args))
        if command == "stop":
            raise RuntimeError("boom")
        return {"echo": command, **args}

    path = tmp_path / "run" / "core.sock"
    srv = transport.LocalApiServer(path, handler).start()
    yield srv, calls
    srv.close()


def test_round_trip_and_private_permissions(server):
    srv, calls = server
    assert stat.S_IMODE(srv.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(srv.path.parent.stat().st_mode) == 0o700
    reply = transport.request(srv.path, "play", {"media": "a.mp4"}, request_id="r1")
    assert reply == {"v": 1, "id": "r1", "ok": True, "result": {"echo": "play", "media": "a.mp4"}}
    assert calls == [("play", {"media": "a.mp4"})]


def test_invalid_requests_never_reach_the_handler(server):
    srv, calls = server
    assert transport.request(srv.path, "nope")["error"]["code"] == "unknown_command"
    assert transport.request(srv.path, "play", {})["error"]["code"] == "bad_arguments"
    assert calls == []


def test_handler_fault_is_reported_without_details_and_server_survives(server):
    srv, _ = server
    reply = transport.request(srv.path, "stop", request_id=7)
    assert reply["error"]["code"] == "internal_error" and "boom" not in json.dumps(reply)
    assert transport.request(srv.path, "status")["ok"] is True


def test_malformed_and_oversized_lines(server):
    srv, calls = server
    assert transport.handle_line(b"\xff\xfe", lambda c, a: None)["error"]["code"] == "bad_request"
    assert transport.handle_line(b"[1]", lambda c, a: None)["error"]["code"] == "bad_request"
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(srv.path))
        sock.sendall(b"x" * (local_api.MAX_MESSAGE_BYTES + 4096))
        reply = json.loads(sock.makefile("rb").readline())
    assert reply["error"]["code"] == "bad_request" and calls == []


def test_foreign_uid_is_dropped_without_reply(tmp_path):
    srv = transport.LocalApiServer(tmp_path / "s" / "c.sock", lambda c, a: "x",
                                   allowed_uid=os.getuid() + 1)
    with pytest.raises(PermissionError):
        srv.start()  # directory owned by us, not by the allowed uid
    srv2 = transport.LocalApiServer(tmp_path / "t" / "c.sock", lambda c, a: "x").start()
    srv2._uid = os.getuid() + 1  # simulate a peer with another uid
    try:
        with pytest.raises((ConnectionError, OSError)):
            transport.request(srv2.path, "status", timeout=2)
    finally:
        srv2.close()


def test_loose_directory_is_refused(tmp_path):
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)
    with pytest.raises(PermissionError):
        transport.LocalApiServer(loose / "c.sock", lambda c, a: None).start()


def test_close_removes_socket_and_allows_restart(tmp_path):
    path = tmp_path / "d" / "c.sock"
    first = transport.LocalApiServer(path, lambda c, a: 1).start()
    first.close()
    assert not path.exists()
    second = transport.LocalApiServer(path, lambda c, a: 2).start()
    try:
        assert transport.request(path, "status")["result"] == 2
    finally:
        second.close()
