"""#10112: the traced child must start however long the parent's sys.path is."""
from __future__ import annotations

from pathlib import Path
import re
import sys

from traced_peak import peak_bytes


def test_a_long_parent_path_does_not_overflow_the_command_line(monkeypatch):
    # Windows caps a whole command line at 32767 characters (WinError 206), Linux one
    # argument at 128 KiB (E2BIG): 400 KiB of path entries overflows either as an argument.
    monkeypatch.setattr(sys, "path", [*sys.path, *(f"/nonexistent/{'x' * 100}/{n}" for n in range(4000))])
    assert peak_bytes("builtins", "bytearray") >= 0


def test_no_other_test_traces_memory_inside_the_shared_worker():
    # Stopping the trace while a leftover thread allocates crashes the whole worker (#9955).
    tracing = re.compile(r"^\s*(?:import|from)\s[^\n]*\btracemalloc\b", re.MULTILINE)
    tests = Path(__file__).resolve().parent
    found = [path.relative_to(tests).as_posix() for path in sorted(tests.rglob("*.py"))
             if tracing.search(path.read_text(encoding="utf-8", errors="ignore"))]
    assert found == ["traced_peak.py"], "measure with traced_peak.peak_bytes instead"
