"""#694: cast_control failure logging carries catalogued codes."""
from __future__ import annotations

from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import errors

SRC = (Path(__file__).resolve().parents[1] / "src" / "cast_control.py").read_text(encoding="utf-8")


def test_cast_control_sites_use_catalogued_codes():
    for code in ("runtime.glib_callback_failed", "runtime.service_restart_failed"):
        assert f'"{code}"' in SRC
        assert code in errors.CATALOGUE
    assert "log_glib=error_log.log" not in SRC
