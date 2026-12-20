"""#694: the daemon logs a catalogued code when the live build cannot be published."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import daemon_launch
import error_log
import errors
import version


def test_unpublished_build_identity_logs_catalogued_code(monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append(kw.get("code")))
    monkeypatch.setattr(daemon_launch.sys, "platform", "linux")
    monkeypatch.setattr(version, "RUNNING_REVISION", "a" * 40)
    monkeypatch.setattr(version, "publish_live_revision", lambda *a, **k: False)
    monkeypatch.setattr(version, "installation_root", lambda p: p)
    daemon_launch.publish_build_identity({})
    assert logged == ["app.build_identity_unpublished"]
    assert logged[0] in errors.CATALOGUE
