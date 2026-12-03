import sys
import threading
import time

import pytest

import local_api_transport as transport
import sc_core_daemon as daemon

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix domain sockets")


def test_socket_path_prefers_runtime_dir():
    assert str(daemon.socket_path({"XDG_RUNTIME_DIR": "/run/user/1"})) == "/run/user/1/smoothcast/core.sock"


def test_daemon_serves_status_refuses_playback_and_stops_cleanly(tmp_path):
    path = tmp_path / "d" / "core.sock"
    stop = threading.Event()
    done = []
    t = threading.Thread(target=lambda: done.append(daemon.run(path, stop)))
    t.start()
    try:
        for _ in range(100):
            if path.exists():
                break
            time.sleep(0.05)
        status = transport.request(path, "status")
        assert status["ok"] and "epoch" in status["result"]
        play = transport.request(path, "play", {"media": "a.mp4"})
        assert play["result"] == {"accepted": False, "reason": "no_receiver_owner", "command": "play"}
    finally:
        stop.set()
        t.join(10)
    assert done == [0] and not path.exists()
