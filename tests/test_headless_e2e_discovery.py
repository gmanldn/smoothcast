"""Headless daemon discovers, selects and plays WITHOUT SMOOTHCAST_RECEIVER (#2007, #3239).

The directly owned core daemon runs with ``gi`` blocked and no receiver env. Discovery is the injected
seam (``SMOOTHCAST_DISCOVERY_FIXTURE``, honoured only under the test context), announcing a
loopback fakecast receiver; the browser-driven flow lists it, selects it, plays, and a
restarted daemon reconnects to the saved choice. Never touches a real LAN.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402

pytestmark = pytest.mark.integration


def start(sandbox, fixture: Path) -> subprocess.Popen:
    env = sandbox.service_env(0)
    env.pop("SMOOTHCAST_RECEIVER")  # the point: no explicit receiver
    env["SMOOTHCAST_DISCOVERY_FIXTURE"] = str(fixture)
    err = sandbox.root / "service.err"
    proc = subprocess.Popen([sys.executable, str(ROOT / "src" / "sc_core_daemon.py")], cwd=sandbox.root,
                            env=env, stdout=subprocess.DEVNULL, stderr=err.open("ab"),
                            start_new_session=True)
    proc.err_path = err  # type: ignore[attr-defined]
    assert e2e.wait_for_socket(sandbox, proc), e2e.stop_process(proc)[-1500:]
    # A ready socket/HTTP response alone may belong to the retiring generation.
    endpoint = sandbox.socket_path.with_name("core.json")
    assert wait_for(lambda: endpoint.exists() and json.loads(
        endpoint.read_text(encoding="utf-8")).get("pid") == proc.pid)
    assert proc.poll() is None
    return proc


def stop_cleanly(sandbox, proc):
    # Signal the actual daemon, not the sc.py wrapper which can exit before
    # its child has finished saving state and releasing the endpoint.
    if os.name == "nt":
        import daemon_service
        daemon_service.request_stop(proc.pid, path=sandbox.socket_path.with_name(
            daemon_service.STOP_REQUEST_NAME))
    else:
        proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=35) == 0, proc.err_path.read_text("utf-8", "replace")[-3000:]
    assert not sandbox.socket_path.exists()
    assert not sandbox.socket_path.with_name("core.json").exists()


def receivers(client) -> list[dict]:
    status, data, _ = client.request("POST", "/api/receivers", {"op": "list"})
    assert status == 200, data
    return data["receivers"]


def fetch_diagnosis(sandbox, receiver, proc) -> str:
    """What the receiver was told to fetch and what the daemon logged (CI-only failures, #6145)."""
    loads = [payload for _, payload in receiver.calls if payload.get("type") == "LOAD"]
    urls = [(load.get("media") or {}).get("contentId") for load in loads]
    try:
        log = proc.err_path.read_text("utf-8", "replace")[-2500:]
    except OSError:
        log = "<service.err unreadable>"
    return (f"receiver fetch errors={receiver.media_fetch_errors}; advertised media urls={urls}; "
            f"portal port={sandbox.portal_port}; daemon stderr tail:\n{log}")


def wait_for(fn, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("condition not reached")


def test_discover_select_play_and_reconnect_after_restart():
    sandbox = e2e.Sandbox()
    receiver = FakeCastReceiver(port=0)
    receiver.start()
    fixture = sandbox.root / "discovery.json"
    fixture.write_text(json.dumps({"cast": [
        {"name": "Fake TV", "host": "127.0.0.1", "port": receiver.port, "uuid": "fake-uuid"}]}))
    media = e2e.tiny_wav(sandbox.media / "clip.wav", 0.3)
    procs = [start(sandbox, fixture)]
    try:
        client = e2e.PortalClient(sandbox.portal_port)
        client.login()
        client.upload(media)
        item = client.queue_ids()[0]
        # No receiver yet: playback is refused, and the discovered TV is published.
        status, _, _ = client.request("POST", "/api/uploads/target", {})
        assert status == 409, "no device is selected, so there is nothing to confirm"
        status, refused, _ = client.request("POST", "/api/action", {"action": "queue_play", "id": item})
        assert status == 409 and "Confirm Play to Device" in refused["error"]
        rows = wait_for(lambda: receivers(client))
        assert rows[0]["name"] == "Fake TV" and rows[0]["selectable"] and not rows[0]["selected"]
        assert wait_for(lambda: client.state().get("receivers"))[0]["id"] == rows[0]["id"]

        status, data, _ = client.request("POST", "/api/receivers", {"op": "select", "id": rows[0]["id"]})
        assert status == 200 and data["selected"] == "Fake TV"
        assert receivers(client)[0]["selected"] is True
        client.play_queue_item(item, wait=60)
        assert client.state()["active"] is True
        wait_for(lambda: any(p.get("type") == "LOAD" for _, p in receiver.calls), timeout=120)

        wait_for(lambda: receiver.media_fetch_results or receiver.media_fetch_errors, timeout=30)
        assert not receiver.media_fetch_errors, fetch_diagnosis(sandbox, receiver, procs[0])
        assert any(result.bytes_received > 0 for result in receiver.media_fetch_results)

        # The tiny clip may already have finished. Stop the daemon directly so
        # reconnection does not depend on winning a race with natural completion.
        stop_cleanly(sandbox, procs[0])
        procs.append(start(sandbox, fixture))
        client = e2e.PortalClient(sandbox.portal_port)
        client.login()
        wait_for(lambda: client.state().get("receiver") == "Fake TV")  # named, not addressed (#8949)
        assert wait_for(lambda: receivers(client))[0]["selected"] is True
    finally:
        for proc in procs:
            if proc.poll() is None:
                e2e.stop_process(proc)
        receiver.stop()
        sandbox.close()
