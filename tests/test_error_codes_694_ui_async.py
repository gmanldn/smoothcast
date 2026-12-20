"""#694: ui_async background job errors log a catalogued code."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import error_log
import errors
import ui_async


def test_job_error_logs_catalogued_code(monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append(kw.get("code")))
    ui_async._log_job_error("job failed", exc_info=False)
    assert logged == ["runtime.background_job_failed"]
    assert logged[0] in errors.CATALOGUE
