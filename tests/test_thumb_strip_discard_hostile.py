"""thumb_strip._discard cleans a failed scratch folder without raising (#5150).

It runs on error paths of the worker thread, so a refused unlink/rmdir, a
vanished file or a nested folder must not replace the real outcome (``[]``).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import thumb_strip

posix_only = pytest.mark.skipif(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                                reason="needs POSIX permissions as a non-root user")


def test_discard_removes_a_plain_scratch_folder(tmp_path):
    scratch = tmp_path / "s"
    scratch.mkdir()
    (scratch / "t0001.jpg").write_bytes(b"x")
    thumb_strip._discard(scratch)
    assert not scratch.exists()


def test_discard_tolerates_nested_folder_and_missing_path(tmp_path):
    scratch = tmp_path / "s"
    (scratch / "inner").mkdir(parents=True)
    (scratch / "t0001.jpg").write_bytes(b"x")
    thumb_strip._discard(scratch)           # a stray sub-folder makes rmdir fail
    thumb_strip._discard(tmp_path / "never-existed")


@posix_only
def test_discard_tolerates_a_read_only_folder(tmp_path):
    scratch = tmp_path / "s"
    scratch.mkdir()
    (scratch / "t0001.jpg").write_bytes(b"x")
    os.chmod(scratch, 0o500)
    try:
        thumb_strip._discard(scratch)       # unlink is refused
    finally:
        os.chmod(scratch, 0o700)
