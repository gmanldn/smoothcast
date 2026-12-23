"""The diagnostics bundle must survive a damaged attempts tree (#5145).

``attempt_log`` promises it never raises into the caller and that files are
size-capped. A restored or damaged install can leave an unreadable attempt
folder or an oversized file; neither may fail or bloat the bundle.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import attempt_log as al

posix_only = pytest.mark.skipif(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                                reason="needs POSIX permissions as a non-root user")


@posix_only
def test_unreadable_attempt_folder_is_skipped_not_fatal(tmp_path):
    good = tmp_path / "attempts" / "a-good"
    good.mkdir(parents=True)
    (good / "ffmpeg.log").write_text("ok")
    locked = tmp_path / "attempts" / "b-locked"
    locked.mkdir()
    os.chmod(locked, 0)
    try:
        result = al.bundle(tmp_path)
    finally:
        os.chmod(locked, 0o700)
    assert result["a-good"] == {"ffmpeg.log": "ok"}


def test_oversized_attempt_file_is_capped_in_the_bundle(tmp_path):
    folder = tmp_path / "attempts" / "a"
    folder.mkdir(parents=True)
    (folder / "huge.log").write_text("x" * (al.MAX_FILE * 8))
    assert len(al.bundle(tmp_path)["a"]["huge.log"]) <= al.MAX_FILE
