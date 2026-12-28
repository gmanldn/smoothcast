"""#694: cast_contract backend failure logging carries a catalogued code."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_contract
import error_log
import errors


def test_backend_failure_logs_catalogued_code(monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append(kw.get("code")))
    cast_contract.log_backend_failure("boom")
    assert logged == ["cast.backend_failure"]
    assert logged[0] in errors.CATALOGUE
