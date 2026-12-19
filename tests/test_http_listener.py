"""Binding an HTTP listener never waits on DNS (#4052): the hosted-macOS stall, on Linux.

On hosted macOS the stdlib ``HTTPServer.server_bind`` reverse lookup (``socket.getfqdn``)
stalled about 35 s in each fresh process. The headless daemon's portal then missed the
30 s readiness budget, the HLS server missed its 5 s start budget (so no CASTV2 LOAD),
and the update-cycle successor never published its endpoint. Here the lookup is made to
fail or hang, as it does there, and every listener must still bind at once.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("scripts", "src"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
import http_listener  # noqa: E402

pytestmark = pytest.mark.integration

# Loaded first by every Python the sandboxed daemon starts: name lookups hang, as on macOS.
STALLED_DNS = '''
import socket, time
def _stall(*_a, **_k):
    time.sleep(120)
    raise OSError("simulated macOS reverse-DNS stall")
socket.getfqdn = socket.gethostbyaddr = _stall
'''


@pytest.fixture
def no_name_lookup(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("a listener bind asked DNS for a name (#4052)")
    monkeypatch.setattr(socket, "getfqdn", refuse)
    monkeypatch.setattr(socket, "gethostbyaddr", refuse)


def _closing(server):
    try:
        host, port = server.server_address[:2]
        assert host == "127.0.0.1" and port > 0
        assert server.server_name == "127.0.0.1"  # the literal address, not a resolved name
        assert server.server_port == port
    finally:
        server.server_close()


def test_every_product_listener_binds_without_a_name_lookup(no_name_lookup, tmp_path):
    import control_api
    import dlna
    import growing_http
    import mesh_http
    import portal
    import server

    _closing(http_listener.HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler))
    _closing(http_listener.ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler))
    _closing(portal._PortalHTTPServer(("127.0.0.1", 0), "123456", lambda *_a: {"ok": True}))
    _closing(growing_http.GrowingServer())
    _closing(control_api.ControlServer(("127.0.0.1", 0), "token", [tmp_path]))
    _closing(mesh_http._Server(("127.0.0.1", 0), BaseHTTPRequestHandler))
    _closing(server.ThreadingHTTPServer(("127.0.0.1", 0), server.H))  # the HLS server process
    media = tmp_path / "film.mp4"
    media.write_bytes(b"\0" * 64)
    progressive = dlna.ProgressiveFileServer(media, receiver_ip="127.0.0.1")
    try:
        assert progressive.httpd.server_name == "127.0.0.1"
    finally:
        progressive.close()


def _stalled_sandbox():
    sandbox = e2e.Sandbox()
    (sandbox.block / "sitecustomize.py").write_text(
        "from receiver_test_fence import install\ninstall()\n" + STALLED_DNS, encoding="utf-8")
    stalled = subprocess.run(
        [sys.executable, "-c", "import socket; print(socket.getfqdn.__name__)"],
        env=sandbox.env(), capture_output=True, text=True, timeout=30, check=False)
    assert stalled.stdout.strip() == "_stall", stalled.stderr  # the simulation is live
    return sandbox


def test_hls_server_answers_within_the_cast_start_budget_while_dns_stalls():
    """``Session._start_server`` gives the HLS server 5 s; a stalled bind meant no LOAD."""
    sandbox = _stalled_sandbox()
    port = e2e.free_port()
    proc = None
    try:
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "src" / "server.py"), "--port", str(port)],
            cwd=sandbox.root, env=sandbox.env(), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + 5.0
        answered = False
        while not answered and time.monotonic() < deadline and proc.poll() is None:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    answered = True
            except OSError:
                time.sleep(0.05)
        assert answered, "HLS server did not listen within 5 s while DNS stalls"
    finally:
        if proc is not None:
            e2e.stop_process(proc)
        sandbox.close()


def test_headless_daemon_is_ready_within_budget_while_dns_stalls():
    """The fakecast fleet's own 30 s budget, with every lookup hanging for 120 s."""
    sandbox = _stalled_sandbox()
    proc = None
    try:
        err = sandbox.root / "daemon.err"
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "src" / "sc_core_daemon.py")], cwd=sandbox.root,
            env=sandbox.service_env(e2e.free_port()),
            stdout=subprocess.DEVNULL, stderr=err.open("wb"), start_new_session=True)
        started = time.monotonic()
        ready = e2e.wait_for_socket(sandbox, proc, 30.0)
        assert ready, (f"daemon not ready after {time.monotonic() - started:.1f}s while DNS "
                       f"stalls:\n{err.read_text('utf-8', 'replace')[-1500:]}")
    finally:
        if proc is not None:
            e2e.stop_process(proc)
        sandbox.close()
