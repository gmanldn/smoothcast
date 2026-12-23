"""An upload file stamped in the future must not block updates forever (#6031)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import auto_update as A  # noqa: E402


def test_far_future_transfer_stamp_is_not_an_active_transfer(tmp_path):
    part = tmp_path / "x.partial"
    part.write_bytes(b"1")
    future = time.time() + 10 * 365 * 86400
    os.utime(part, (future, future))
    assert A.transfers_busy([tmp_path]) is False


def test_recent_transfer_stamp_still_blocks(tmp_path):
    part = tmp_path / "x.partial"
    part.write_bytes(b"1")
    recent = time.time() - 5
    os.utime(part, (recent, recent))
    assert A.transfers_busy([tmp_path]) is True
