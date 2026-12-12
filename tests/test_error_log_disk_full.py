"""The error log must never raise into the failure handler that called it (#5144)."""
import errno
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import error_log  # noqa: E402


def test_a_log_that_cannot_be_written_does_not_raise_and_keeps_the_entry(tmp_path):
    path = tmp_path / "errors.log"
    path.mkdir()                       # opening it for append fails with an OSError
    el = error_log.ErrorLog(path)
    el.add("first")                    # a full or unwritable disk is not a reason to break the caller
    assert [line.endswith("  first") for line in el.read()] == [True]


def test_a_failed_compaction_on_a_full_disk_does_not_raise(tmp_path, monkeypatch):
    el = error_log.ErrorLog(tmp_path / "errors.log")
    monkeypatch.setattr(error_log, "MAX_LOG_BYTES", 10)
    full = OSError(errno.ENOSPC, "No space left on device")
    with mock.patch.object(error_log.store, "replace_bytes", side_effect=full):
        el.add("a message longer than the tiny byte limit")
    assert len(el.read()) == 1
