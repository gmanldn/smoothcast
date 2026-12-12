"""Daemon identity must fail closed when proc ownership is unavailable."""
import os

import core_process


def test_proc_owner_and_argv_fences(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    proc.mkdir()
    process = proc / "123"
    process.mkdir()
    (process / "cmdline").write_bytes(b"python3\0sc_core_daemon.py\0")
    uid = process.stat().st_uid
    monkeypatch.setattr(os, "getuid", lambda: uid, raising=False)
    assert core_process.is_core_process(123, proc_root=proc)
    assert not core_process.is_core_process(456, proc_root=proc)
    monkeypatch.setattr(os, "getuid", lambda: uid + 1, raising=False)
    assert not core_process.is_core_process(123, proc_root=proc)
    monkeypatch.setattr(os, "getuid", lambda: uid, raising=False)
    (process / "cmdline").write_bytes(b"python3\0unrelated.py\0")
    assert not core_process.is_core_process(123, proc_root=proc)
    (process / "cmdline").write_bytes(b"python3\0sc_core_daemon.py\0")
    monkeypatch.delattr(os, "getuid", raising=False)
    assert not core_process.is_core_process(123, proc_root=proc)


def test_no_proc_no_longer_trusts_bare_liveness_but_cmdline_injection_still_works(tmp_path):
    assert not core_process.is_core_process(123, proc_root=tmp_path / "absent", process_info=lambda _: None)
    assert not core_process.is_core_process(123, cmdline=lambda _: ["python3", "unrelated.py"])
    assert core_process.is_core_process(123, cmdline=lambda _: ["smoothcast", "--core"])
