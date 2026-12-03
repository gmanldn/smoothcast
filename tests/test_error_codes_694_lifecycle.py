"""#694: cast_app_lifecycle logs a catalogued code when the live build cannot be published."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_app_lifecycle
import demo_mode
import error_log
import errors
import version


def test_unpublished_build_identity_logs_catalogued_code(monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append(kw.get("code")))
    monkeypatch.setattr(cast_app_lifecycle.sys, "platform", "linux")
    monkeypatch.setattr(demo_mode, "active", lambda: False)
    monkeypatch.setattr(version, "publish_live_revision", lambda *a, **k: False)
    monkeypatch.setattr(version, "installation_root", lambda p: p)
    owner = SimpleNamespace(selftest=False, _run_revision="abc")
    cast_app_lifecycle.AppLifecycleMixin._publish_live_build(owner)
    assert logged == ["app.build_identity_unpublished"]
    assert logged[0] in errors.CATALOGUE
