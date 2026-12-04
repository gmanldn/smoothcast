"""#694: portal_host_core shutdown logging carries a catalogued code."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_host_core
import error_log
import errors


def test_shutdown_plan_and_slow_report_log_catalogued_code(monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append(kw.get("code")))
    window = SimpleNamespace()
    plan = portal_host_core.shutdown_plan_for(window)
    plan._log("step failed")
    assert logged == ["runtime.shutdown_slow"]
    assert logged[0] in errors.CATALOGUE
