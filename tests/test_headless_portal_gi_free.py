"""Headless ratchet (#2007): the web UI serving path must never import ``gi``.

GTK is being retired in favour of the web UI, so everything the browser touches
(portal HTTP server, login, status, settings, export, update status) and the
windowless ``--core`` daemon must run in a process where PyGObject is absent.
The probe runs in a fresh interpreter with a meta-path hook that raises on
``gi`` and the GTK-only modules, so a stray top-level import fails here.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

PROBE = r'''
import json
import sys
import threading
from http.client import HTTPConnection

BLOCKED = {"gi", "cast_control", "cast_ui", "cast_widgets", "find_ui", "panel_ui",
           "preferences_ui"}

class RejectGUI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ImportError("GUI dependency in the headless path: " + fullname)
        return None

sys.meta_path.insert(0, RejectGUI())
sys.path.insert(0, sys.argv[1])

import portal
import portal_dispatch  # noqa: F401 - host dispatch used by every portal command
import portal_host_receivers  # noqa: F401
import portal_service  # noqa: F401
import sc_core_daemon  # noqa: F401 - what `sc.py --core` runs
import web_launch  # noqa: F401 - default-launch decision

seen = []
server = portal._PortalHTTPServer(("127.0.0.1", 0), "123456",
                                  lambda action, payload: seen.append(action) or {"ok": True})
port = server.server_address[1]
threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                 daemon=True).start()
host = f"127.0.0.1:{port}"


def request(method, path, body=None, cookie=None):
    headers = {"Host": host, "Origin": "http://" + host}
    if cookie:
        headers["Cookie"] = cookie
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    conn = HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        conn.close()


try:
    status, page, _ = request("GET", "/")
    assert status == 200 and b"<html" in page.lower(), status
    assert request("GET", "/api/status")[0] == 401  # login required first
    status, _, headers = request("POST", "/api/login", {"pin": "123456", "name": "Host"})
    assert status == 200, status
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    for path in ("/api/status", "/api/settings", "/api/export"):
        status, _, _ = request("GET", path, cookie=cookie)
        assert status == 200, (path, status)
    assert request("GET", "/api/update", cookie=cookie)[0] in (200, 503)
finally:
    server.shutdown()
    server.server_close()

leaked = sorted(name for name in sys.modules if name.split(".")[0] in BLOCKED)
assert not leaked, leaked
print("OK")
'''


def test_web_serving_path_runs_without_gi():
    result = subprocess.run([sys.executable, "-I", "-c", PROBE, str(SRC)],
                            capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert result.returncode == 0 and result.stdout.strip() == "OK", result.stderr[-1500:]
