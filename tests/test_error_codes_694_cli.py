"""#694: the cli last-resort handler logs a catalogued code."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cli
import error_log
import errors


def test_cli_failure_logs_catalogued_code(monkeypatch, capsys):
    logged = []
    monkeypatch.setattr(error_log, "log", lambda msg, **kw: logged.append(kw.get("code")))

    def boom():
        raise RuntimeError("synthetic")

    monkeypatch.setattr(cli, "_main", boom)
    assert cli.main() == 1
    assert logged == ["app.cli_failed"]
    assert logged[0] in errors.CATALOGUE
