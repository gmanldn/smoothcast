"""Runs on every platform: without POSIX directory descriptors the mailbox refuses, never degrades."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_mailbox as pm
from promotion_mailbox import Mailbox, MailboxError


def test_mailbox_fails_closed_without_posix_descriptors(tmp_path, monkeypatch):
    """Where a private directory cannot be proven (Windows), no grant is ever read or written."""
    monkeypatch.setattr(pm, "_POSIX_DIRFD", False)
    box = Mailbox(tmp_path, b"x" * 32)
    with pytest.raises(MailboxError, match="POSIX"):
        with box._directory():
            pytest.fail("must not yield a directory")
