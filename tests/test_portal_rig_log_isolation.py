"""#9809: probe and screenshot scripts run the portal rig outside pytest, in the user's HOME."""
import os
import subprocess
import sys
from pathlib import Path

import error_log
import test_portal

ROOT = Path(__file__).resolve().parents[1]
PROBE = """
import sys, time
sys.path[:0] = [{src!r}, {tests!r}]
from test_portal import PortalRig, login
rig = PortalRig()
try:
    _, data, cookie = login(rig)
    status, _, _ = rig.request("POST", "/api/transcript", {{"op": "status"}}, cookie=cookie,
                               csrf=data["csrf"], origin="http://" + rig.host)
    assert status == 500, status  # the rig's "accepted" reply: a fault this run must log
finally:
    rig.close()
"""


def test_a_probe_outside_pytest_never_writes_the_users_error_log(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "PYTEST_"))}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), APPDATA=str(tmp_path / "AppData"),
               PYTHONPATH=os.pathsep.join(filter(None, sys.path)))  # pytest may live under the real HOME
    probe = PROBE.format(src=str(ROOT / "src"), tests=str(ROOT / "tests"))
    done = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    written = [p for p in tmp_path.rglob("errors.log") if p.stat().st_size]
    assert written == [], written[0].read_text()


def test_the_rig_keeps_pytests_own_log_without_pytest_version(monkeypatch):
    sentinel = object()  # pytest 8.0 and 8.1 set no PYTEST_VERSION
    monkeypatch.setattr(error_log, "LOG", sentinel)
    monkeypatch.delenv("PYTEST_VERSION", raising=False)
    test_portal._keep_out_of_the_users_log()
    assert error_log.LOG is sentinel
