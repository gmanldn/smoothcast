"""pytest_permit must import and serialise identical runs without fcntl (Windows, #4018)."""
from __future__ import annotations

import builtins
import importlib
import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))


def _import_without_fcntl(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "fcntl":
            raise ImportError("No module named 'fcntl'")
        if name == "msvcrt":
            return fake_msvcrt
        return real_import(name, *args, **kwargs)

    held: dict[tuple[int, int], int] = {}

    def locking(fd, mode, nbytes):
        assert nbytes == 1
        stat = os.fstat(fd)
        identity = (stat.st_dev, stat.st_ino)
        if mode == fake_msvcrt.LK_NBLCK:
            if identity in held:
                raise OSError("locked")
            held[identity] = fd
        elif mode == fake_msvcrt.LK_UNLCK:
            assert held.pop(identity) == fd

    fake_msvcrt = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
    # Only the plugin modules see the fake; stdlib (subprocess) keeps its real platform view.
    import hashlib, signal, subprocess, threading  # noqa: F401,E401
    monkeypatch.delitem(sys.modules, "fcntl", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    for name in ("process_budget", "pytest_permit"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    budget = importlib.import_module("process_budget")
    permit = importlib.import_module("pytest_permit")
    monkeypatch.setattr(builtins, "__import__", real_import)
    return budget, permit


def test_imports_and_locks_without_fcntl(monkeypatch, tmp_path):
    budget, permit = _import_without_fcntl(monkeypatch)
    try:
        assert budget.fcntl is None
        assert not hasattr(permit, "fcntl")
        lock = permit.serialize_identical("k", wait=0, root=tmp_path)
        assert lock is not None
        assert (tmp_path / "identical-k.lock").read_text().strip().isdigit()
        budget._unlock(lock)
        assert lock.closed
    finally:
        for name in ("process_budget", "pytest_permit"):
            sys.modules.pop(name, None)


def test_host_gate_without_fcntl_or_getloadavg(monkeypatch):
    _budget, permit = _import_without_fcntl(monkeypatch)
    try:
        monkeypatch.delattr(permit.os, "getloadavg", raising=False)
        assert permit._load1() is None
        assert permit.overload_reason({}, mem_mib=None) is None
        assert permit.overload_reason({}, load=99.0, mem_mib=None)
    finally:
        for name in ("process_budget", "pytest_permit"):
            sys.modules.pop(name, None)


def test_identical_runs_exclude_each_other_without_fcntl(monkeypatch, tmp_path):
    budget, permit = _import_without_fcntl(monkeypatch)
    first = other = again = None
    try:
        assert budget.fcntl is None
        first = permit.serialize_identical("same", wait=0, root=tmp_path)
        assert first is not None
        messages = []
        assert permit.serialize_identical("same", wait=0, root=tmp_path,
                                          say=messages.append) is None
        assert len(messages) == 1 and "already running" in messages[0]
        other = permit.serialize_identical("different", wait=0, root=tmp_path)
        assert other is not None
        budget._unlock(first)
        assert first.closed
        again = permit.serialize_identical("same", wait=0, root=tmp_path)
        assert again is not None
    finally:
        for handle in (first, other, again):
            if handle is not None and not handle.closed:
                budget._unlock(handle)
        for name in ("process_budget", "pytest_permit"):
            sys.modules.pop(name, None)
