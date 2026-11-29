"""Unexpected DLNA worker failures must reach a boundary, not vanish silently.

A single broken LAN responder is isolated and reported once as a count. The
exception message is never surfaced: it may carry untrusted responder URLs,
titles or tokens (see tests/test_dlna_discovery_failures.py).
"""
from concurrent.futures import Future
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import dlna


def test_unexpected_inspection_error_is_isolated_and_reported_once(caplog):
    inspection = Future()
    inspection.set_exception(RuntimeError("bug in renderer inspection"))

    with caplog.at_level("WARNING", logger="dlna"):
        found = dlna._collect_responsive_renderers([inspection])

    assert found == []
    assert len(caplog.records) == 1
    assert "1 failed renderer inspections" in caplog.text
    assert "bug in renderer inspection" not in caplog.text
