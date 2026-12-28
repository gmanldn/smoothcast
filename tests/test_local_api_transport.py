import json
import os
import socket
import stat
import sys

import pytest

import local_api
import local_api_transport as transport

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets")


@pytest.fixture
def server(short_ipc_path):
    calls = []

    def handler(command, args):
        calls.append((command, args))
        if command == "stop":
            raise RuntimeError("boom")
        return {"echo": command, **args}

    path = short_ipc_path / "run" / "core.sock"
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


def test_foreign_uid_is_dropped_without_reply(short_ipc_path):
    srv = transport.LocalApiServer(short_ipc_path / "s" / "c.sock", lambda c, a: "x",
                                   allowed_uid=os.getuid() + 1)
    with pytest.raises(PermissionError):
        srv.start()  # directory owned by us, not by the allowed uid
    srv2 = transport.LocalApiServer(short_ipc_path / "t" / "c.sock", lambda c, a: "x").start()
    srv2._uid = os.getuid() + 1  # simulate a peer with another uid
    try:
        with pytest.raises((ConnectionError, OSError)):
            transport.request(srv2.path, "status", timeout=2)
    finally:
        srv2.close()


def test_loose_directory_is_refused(short_ipc_path):
    loose = short_ipc_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)
    with pytest.raises(PermissionError):
        transport.LocalApiServer(loose / "c.sock", lambda c, a: None).start()


def test_close_removes_socket_and_allows_restart(short_ipc_path):
    path = short_ipc_path / "d" / "c.sock"
    first = transport.LocalApiServer(path, lambda c, a: 1).start()
    first.close()
    assert not path.exists()
    second = transport.LocalApiServer(path, lambda c, a: 2).start()
    try:
        assert transport.request(path, "status")["result"] == 2
    finally:
        second.close()


def test_deeply_nested_json_is_bad_request_not_a_crash():
    raw = b"[" * 5000 + b"]" * 5000
    assert transport.handle_line(raw, lambda c, a: None)["error"]["code"] == "bad_request"


def test_unencodable_result_gets_internal_error_reply(short_ipc_path):
    path = short_ipc_path / "run" / "core.sock"
    srv = transport.LocalApiServer(path, lambda c, a: {"bad": {1, 2}}).start()
    try:
        reply = transport.request(path, "status", request_id=9)
        assert reply["error"]["code"] == "internal_error" and reply["id"] == 9
    finally:
        srv.close()


def test_transient_accept_error_does_not_end_serving(short_ipc_path, monkeypatch):
    import errno
    import threading

    injected = threading.Event()
    bind = transport.LocalApiServer._bind_unix

    class Flaky:
        def __init__(self, real):
            self.real = real

        def accept(self):
            if not injected.is_set():
                injected.set()
                raise OSError(errno.EMFILE, "Too many open files")
            return self.real.accept()

        def __getattr__(self, name):
            return getattr(self.real, name)

    # Install the wrapper before start() spawns the listener. Swapping
    # srv._sock afterwards races an already-blocked real accept().
    monkeypatch.setattr(transport.LocalApiServer, "_bind_unix",
                        lambda self: Flaky(bind(self)))
    path = short_ipc_path / "run" / "core.sock"
    srv = transport.LocalApiServer(path, lambda c, a: {"echo": c}).start()
    try:
        assert injected.wait(2), "listener never exercised the injected accept error"
        for request_id in (1, 2):
            assert transport.request(path, "status", request_id=request_id) == {
                "v": 1, "id": request_id, "ok": True, "result": {"echo": "status"}}
    finally:
        srv.close()
    assert not path.exists()


def test_second_server_on_live_socket_is_refused_and_leaves_owner_serving(server):
    srv, _ = server
    rival = transport.LocalApiServer(srv.path, lambda c, a: {"rival": True})
    with pytest.raises(transport.AlreadyRunning):
        rival.start()
    rival.close()  # a refused rival must not unlink the live owner's socket
    assert srv.path.is_socket()
    assert transport.request(srv.path, "play", {"media": "a.mp4"})["result"]["echo"] == "play"


def test_stale_socket_left_by_dead_owner_is_replaced(short_ipc_path):
    path = short_ipc_path / "run" / "core.sock"
    path.parent.mkdir(mode=0o700)
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(path))
    dead.close()  # socket file remains, nobody listens, no lock held
    srv = transport.LocalApiServer(path, lambda c, a: {"fresh": True}).start()
    try:
        assert transport.request(path, "play", {"media": "a.mp4"})["result"] == {"fresh": True}
    finally:
        srv.close()
    assert not path.exists()


def test_non_socket_file_at_path_is_never_deleted(short_ipc_path):
    path = short_ipc_path / "run" / "core.sock"
    path.parent.mkdir(mode=0o700)
    path.write_text("user data")
    srv = transport.LocalApiServer(path, lambda c, a: None)
    with pytest.raises(OSError):
        srv.start()
    srv.close()
    assert path.read_text() == "user data"



def test_close_wakes_listener_before_join():
    from unittest.mock import Mock

    srv = transport.LocalApiServer("unused", lambda *_: None)
    calls = []
    srv._sock = Mock()
    srv._sock.shutdown.side_effect = lambda *a: calls.append("wake")
    srv._sock.close.side_effect = lambda: calls.append("close")
    srv._thread = Mock()
    srv._thread.join.side_effect = lambda **kw: calls.append("join")
    srv.close()
    assert calls == ["wake", "join", "close"]
    assert srv._sock is None


def test_failed_listener_worker_rolls_back_endpoint(short_ipc_path, monkeypatch):
    runtime = transport.task_runtime.shared()
    original = runtime.spawn_daemon
    monkeypatch.setattr(runtime, "spawn_daemon", lambda *a, **kw: None)
    path = short_ipc_path / "rollback" / "core.sock"
    srv = transport.LocalApiServer(path, lambda *_: None)
    with pytest.raises(RuntimeError, match="worker unavailable"):
        srv.start()
    assert not path.exists()
    assert srv._sock is None and srv._lock_fd is None
    monkeypatch.setattr(runtime, "spawn_daemon", original)
    replacement = transport.LocalApiServer(path, lambda *_: 1).start()
    try:
        assert transport.request(path, "status")["result"] == 1
    finally:
        replacement.close()


def test_cancelled_accepted_client_is_closed_without_dispatch():
    from unittest.mock import Mock

    handler = Mock()
    srv = transport.LocalApiServer("unused", handler)
    srv._scope.cancel()
    client, remote = socket.socketpair()
    try:
        srv._client(client)
        assert client.fileno() == -1
        handler.assert_not_called()
    finally:
        remote.close()


def test_accept_returning_after_stop_closes_connection(monkeypatch):
    from unittest.mock import Mock

    srv = transport.LocalApiServer("unused", lambda *_: None)
    listener, conn = Mock(), Mock()
    def accept():
        srv._stop.set()
        return conn, None
    listener.accept.side_effect = accept
    srv._sock = listener
    runtime = transport.task_runtime.shared()
    monkeypatch.setattr(runtime, "spawn_daemon", lambda *a, **kw: pytest.fail("late client spawned"))
    srv._serve()
    conn.close.assert_called_once_with()


def test_close_cancels_the_client_scope_so_late_clients_are_dropped(short_ipc_path):
    path = short_ipc_path / "scope" / "core.sock"
    srv = transport.LocalApiServer(path, lambda *_: 1).start()
    scope = srv._scope
    assert not scope.cancelled
    srv.close()
    assert scope.cancelled


def test_cancellation_during_read_never_dispatches_or_replies(monkeypatch):
    from unittest.mock import Mock

    handler = Mock()
    srv = transport.LocalApiServer("unused", handler)
    client, remote = socket.socketpair()
    monkeypatch.setattr(transport, "_read_line", lambda conn: srv._scope.cancel() or b'{"op":"status"}')
    try:
        remote.settimeout(1)
        srv._client(client)
        handler.assert_not_called()
        assert client.fileno() == -1
        assert remote.recv(16) == b""  # closed without a reply
    finally:
        remote.close()


@pytest.mark.parametrize("spawned", ["none", "raises"])
def test_accepted_connection_is_closed_when_no_worker_takes_it(monkeypatch, spawned):
    from unittest.mock import Mock

    srv = transport.LocalApiServer("unused", lambda *_: None)
    listener, conn = Mock(), Mock()
    calls = []

    def accept():
        calls.append(1)
        if len(calls) > 1:
            srv._stop.set()
            raise OSError("done")
        return conn, None
    listener.accept.side_effect = accept
    srv._sock = listener

    def spawn(*a, **kw):
        if spawned == "raises":
            raise RuntimeError("no workers")

    monkeypatch.setattr(transport.task_runtime.shared(), "spawn_daemon", spawn)
    if spawned == "raises":
        with pytest.raises(RuntimeError):
            srv._serve()
    else:
        srv._serve()
    conn.close.assert_called_once_with()
    # A rejected worker must not permanently consume one client slot.
    for _ in range(transport.MAX_CLIENTS):
        assert srv._client_slots.acquire(blocking=False)
    assert not srv._client_slots.acquire(blocking=False)
    for _ in range(transport.MAX_CLIENTS):
        srv._client_slots.release()


def test_cancelled_scope_still_runs_cleanup_of_an_accepted_client(monkeypatch):
    """The worker must still run after cancellation, or the accepted socket would leak open."""
    srv = transport.LocalApiServer("unused", lambda *_: None)
    listener = type("L", (), {})()
    client, remote = socket.socketpair()
    seen = []
    def accept():
        srv._scope.cancel()  # cancellation wins before the worker's first instruction
        seen.append(1)
        if len(seen) > 1:
            srv._stop.set()
            raise OSError("done")
        return client, None
    listener.accept = accept
    srv._sock = listener
    try:
        remote.settimeout(5)
        srv._serve()
        assert remote.recv(16) == b""  # worker ran, closed the accepted socket
    finally:
        remote.close()
        client.close()


def test_cancelled_client_never_reads_peer_input(monkeypatch):
    srv = transport.LocalApiServer("unused", lambda *_: pytest.fail("dispatched"))
    srv._scope.cancel()
    monkeypatch.setattr(transport, "_read_line", lambda conn: pytest.fail("read after cancel"))
    client, remote = socket.socketpair()
    try:
        srv._client(client)
        assert client.fileno() == -1
    finally:
        remote.close()


def test_client_admission_is_bounded_and_recovers(short_ipc_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    monkeypatch.setattr(transport, "MAX_CLIENTS", 2, raising=False)
    both_entered, release = threading.Event(), threading.Event()
    calls = []
    lock = threading.Lock()

    def handler(command, args):
        with lock:
            calls.append(command)
            if len(calls) == 2:
                both_entered.set()
        if command == "play":
            assert release.wait(5)
        return command

    path = short_ipc_path / "bounded" / "core.sock"
    srv = transport.LocalApiServer(path, handler).start()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            held = [pool.submit(transport.request, path, "play", {"media": "test"}) for _ in range(2)]
            try:
                assert both_entered.wait(2)
                with pytest.raises((OSError, ConnectionError)):
                    transport.request(path, "status", timeout=1)
                assert calls == ["play", "play"]
            finally:
                release.set()
            assert all(f.result(timeout=2)["ok"] for f in held)
        # The response can reach the caller just before the worker's finally.
        # Wait for admission retirement, then verify a fresh real request.
        import time
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                assert transport.request(path, "status", timeout=0.5)["ok"]
                break
            except (OSError, ConnectionError):
                time.sleep(0.01)
        else:
            pytest.fail("IPC admission never recovered")
    finally:
        release.set()
        srv.close()
