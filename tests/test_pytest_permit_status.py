"""`pytest_permit.py status` is a read-only host view (#7428)."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import pytest_permit  # noqa: E402


def _proc(tmp_path, pid, cmd):
    d = tmp_path / str(pid)
    d.mkdir()
    (d / "cmdline").write_bytes(cmd.replace(" ", "\0").encode())


def test_status_lists_holders_and_open_gate(tmp_path):
    _proc(tmp_path, 4242, "python3 -m pytest -q tests/test_x.py")
    out = pytest_permit.status_report(proc=str(tmp_path), load=1.0, mem_mib=4096)
    assert "pid 4242" in out and "gate: open" in out
    assert "load1: 1.0" in out and "4096 MiB" in out


def test_status_reports_overload_and_no_holders(tmp_path):
    out = pytest_permit.status_report(proc=str(tmp_path), load=50.0, mem_mib=4096)
    assert "pytest runs: none" in out
    assert "gate: load1" in out


def test_status_is_read_only(tmp_path):
    before = sorted(os.listdir(tmp_path))
    pytest_permit.status_report(proc=str(tmp_path), load=1.0, mem_mib=4096)
    assert sorted(os.listdir(tmp_path)) == before
