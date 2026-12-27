"""#10112: the traced child must start however long the parent's sys.path is."""
from __future__ import annotations

import sys

from traced_peak import peak_bytes


def test_a_long_parent_path_does_not_overflow_the_command_line(monkeypatch):
    # Windows caps a whole command line at 32767 characters (WinError 206), Linux one
    # argument at 128 KiB (E2BIG): 400 KiB of path entries overflows either as an argument.
    monkeypatch.setattr(sys, "path", [*sys.path, *(f"/nonexistent/{'x' * 100}/{n}" for n in range(4000))])
    assert peak_bytes("builtins", "bytearray") >= 0
