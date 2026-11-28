"""Unexpected sender failures reach the normal failure boundary (#694)."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import pytest
import wake_on_lan as w


def test_wake_sender_programming_error_is_not_reported_as_unavailable():
    def broken_sender(*_args):
        raise RuntimeError("bug in sender")

    wake = w.Wake(lambda: 0.0)
    with pytest.raises(RuntimeError, match="bug in sender"):
        wake.start(
            "Bedroom PC",
            {"mac": "AA:bb:CC:01:02:03", "broadcast": "10.0.0.255"},
            ["node-1"],
            broken_sender,
        )
    assert wake.started == {}
