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
import portal_host_ops
import portal_library_attach
import portal_update_runner
import portal_dispatch  # noqa: F401 - host dispatch used by every portal command
import portal_host_receivers  # noqa: F401
import portal_service  # noqa: F401
import portal_status
import portal_status_view
import sc_core_daemon  # noqa: F401 - what `sc.py --core` runs
import web_launch  # noqa: F401 - default-launch decision


class HeadlessOwner:
    """Minimal GTK-free owner: portal_dispatch + portal_host_ops, injected scheduler."""
    _closing = False

    def __init__(self):
        self.cfg = {"color_scheme": "prefer-dark", "auto_theme": True, "quality": "auto"}
        self.saved = []

    def _publish_portal_status(self):
        pass

    def _portal_handle(self, operation, payload):
        if operation == "settings_update":
            return portal_host_ops.settings_update(
                self.cfg, payload, save=lambda cfg: self.saved.append(dict(cfg)))
        if operation == "room_rename":
            return portal_host_ops.room_rename(
                self.cfg, payload, save=lambda cfg: self.saved.append(dict(cfg)))
        if operation == "music_autogain":
            return portal_host_ops.music_autogain(
                self.cfg, payload, save=lambda cfg: self.saved.append(dict(cfg)))
        if operation == "upload_target":
            return portal_host_ops.upload_target(
                self.cfg, receiver="Den TV", host="192.0.2.9", state="IDLE",
                has_info=True, active=False)
        raise AssertionError(operation)


class ImmediateScheduler:
    def idle_add(self, callback):
        callback()
        return 1

    def source_remove(self, token):
        return False


owner = HeadlessOwner()
values = portal_dispatch.dispatch(
    owner, "settings_update", {"key": "color_scheme", "value": "force-light"},
    scheduler=ImmediateScheduler())
assert values["color_scheme"] == "force-light" and values["auto_theme"] is False, values
assert owner.cfg["auto_theme"] is False and owner.saved[-1]["color_scheme"] == "force-light"
assert set(values) == set(portal_host_ops.settings_read(owner.cfg))
try:
    portal_dispatch.dispatch(owner, "settings_update", {"key": "nope", "value": 1},
                             scheduler=ImmediateScheduler())
except portal_dispatch.PortalRequestError as exc:
    assert exc.status == 400
else:
    raise AssertionError("unknown setting accepted")

renamed = portal_dispatch.dispatch(owner, "room_rename", {"name": "  Den \n Room "},
                                    scheduler=ImmediateScheduler())
assert renamed == {"name": "Den Room"} and owner.cfg["room_name"] == "Den Room", renamed
assert portal_dispatch.dispatch(owner, "music_autogain", {"value": True},
                                scheduler=ImmediateScheduler()) == "Music autogain enabled."
assert owner.cfg["music_autogain"] is True and owner.saved[-1]["music_autogain"] is True
try:
    portal_dispatch.dispatch(owner, "music_autogain", {"value": 1},
                             scheduler=ImmediateScheduler())
except portal_dispatch.PortalRequestError as exc:
    assert exc.status == 400
else:
    raise AssertionError("non-boolean autogain accepted")

target = portal_dispatch.dispatch(owner, "upload_target", {}, scheduler=ImmediateScheduler())
assert target["receiver"] == "Den TV" and len(target["target_id"]) == 64 and not target["active"]

# Status snapshot through portal_dispatch with fake ports (#2007 step 2).
class _Tracker:
    known = True
    rate = 1.0


class _StatusHost:
    cfg = {"music_autogain": True}
    queue = ["/m/a.mkv", "/m/b.mkv"]
    now_playing = "/m/a.mkv"
    session = None
    external = False
    busy = False
    device_info = {}
    device_state = "IDLE"
    tracker = _Tracker()
    media = None
    _network_activity_entries = []

    def _device(self):
        return "Den TV"

    def _device_host(self, name):
        return "192.0.2.9"

    def _portal_timing(self):
        return 12.5, 100.0

    def _portal_queue_status(self):
        return [{"id": "x", "title": "a"}]

    def _portal_observe_queue(self):
        return 4

    def _portal_copy_status(self):
        return []


class StatusOwner(HeadlessOwner):
    def __init__(self):
        super().__init__()
        self.host = _StatusHost()
        self._portal_status = portal_status.PublishedStatus()
        self._portal_status.publish(portal_status_view.build(self.host, title=""))


snap = portal_dispatch.dispatch(StatusOwner(), "status", {}, scheduler=ImmediateScheduler())
assert snap["title"] == "a" and snap["receiver"] == "Den TV", snap
assert snap["position"] == 12.5 and snap["queue_total"] == 2 and snap["queue_revision"] == 4
assert snap["active"] is False and snap["music_autogain"] is True and snap["can_seek"] is False

import pathlib
import tempfile

with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    # An installed tree without setup/ cannot bootstrap: honest "unavailable", never git.
    runner = portal_update_runner.build_runner({}, root=root, busy=lambda: False,
                                               quit_app=lambda: None)
    assert runner.snapshot()["can_update"] is False
    (root / ".git").mkdir()
    checkout = portal_update_runner.build_runner({}, root=root, busy=lambda: False,
                                                 quit_app=lambda: None)
    assert type(checkout).__name__ == "UpdateRunner", type(checkout)


class Srv:
    library_replication = None


handles = portal_library_attach.LibraryHandles()
srv = Srv()
portal_library_attach.ensure_indexer({"library_indexer": False}, srv, handles, [],
                                     busy=lambda: False)
assert handles.indexer is None and not hasattr(srv, "library_search")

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
