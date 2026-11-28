"""Unexpected DLNA worker failures must reach the caller's failure boundary."""
from concurrent.futures import Future
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import pytest
import dlna


def test_discovery_does_not_swallow_unexpected_inspection_error():
    inspection = Future()
    inspection.set_exception(RuntimeError("bug in renderer inspection"))

    with pytest.raises(RuntimeError, match="bug in renderer inspection"):
        dlna._collect_responsive_renderers([inspection])
