"""Headless tests for the wedged-main-loop stack capture (#1849)."""
from __future__ import annotations

import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import stall_diagnostics  # noqa: E402


def _reset():
    stall_diagnostics.disable()


def test_dump_is_a_noop_until_enabled(tmp_path):
    _reset()
    assert stall_diagnostics.enabled() is False
    assert stall_diagnostics.dump(tag="noop") is False


def test_enable_routes_captures_to_a_private_bounded_file(tmp_path):
    path = tmp_path / "stalls.log"
    try:
        assert stall_diagnostics.enable(path) is True
        assert stall_diagnostics.enabled() is True
        assert stall_diagnostics.enable(path) is False     # idempotent
        assert stall_diagnostics.dump(tag="unit-marker", force=True) is True
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "unit-marker" in text and "Thread" in text
    finally:
        _reset()
    assert stall_diagnostics.enabled() is False
    if os.name == "posix":
        assert (path.stat().st_mode & 0o077) == 0


def test_dumps_are_rate_limited(tmp_path):
    path = tmp_path / "stalls.log"
    try:
        assert stall_diagnostics.enable(path) is True
        assert stall_diagnostics.dump(tag="first", now=1000.0) is True
        assert stall_diagnostics.dump(tag="second", now=1000.5) is False   # too soon
        assert stall_diagnostics.dump(tag="third", now=1006.0) is True     # after the interval
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "first" in text and "third" in text and "second" not in text
    finally:
        _reset()


def test_a_full_log_refuses_further_writes(tmp_path):
    path = tmp_path / "stalls.log"
    try:
        assert stall_diagnostics.enable(path) is True
        assert stall_diagnostics.dump(tag="one", force=True) is True
        # Simulate a log that reached its ceiling without unbounded growth.
        with path.open("ab") as handle:
            handle.write(b"x" * (stall_diagnostics.MAX_LOG_BYTES + 1))
        assert stall_diagnostics.dump(tag="overflow", force=True) is False
    finally:
        _reset()


def test_disable_is_idempotent():
    _reset()
    _reset()
    assert stall_diagnostics.enabled() is False
