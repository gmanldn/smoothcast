"""pytest_permit must import and serialise identical runs without fcntl (Windows, #4018)."""
from __future__ import annotations

import builtins
import importlib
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

    held: set[int] = set()

    def locking(fd, mode, nbytes):
        if mode == fake_msvcrt.LK_NBLCK:
            if fd in held:
                raise OSError("locked")
            held.add(fd)
        elif mode == fake_msvcrt.LK_UNLCK:
            held.discard(fd)

    fake_msvcrt = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
    # Only the plugin modules see the fake; stdlib (subprocess) keeps its real platform view.
    import hashlib, signal, subprocess, threading  # noqa: F401,E401
    monkeypatch.delitem(sys.modules, "fcntl", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    for name in ("process_budget", "pytest_permit"):
        sys.modules.pop(name, None)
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


def test_permit_plugin_never_names_fcntl_directly():
    # A POSIX-only import would stop pytest loading the plugin on Windows and drop every
    # lane's JUnit (#4018); the portable lock lives in process_budget.
    source = (ROOT / "scripts" / "ci" / "pytest_permit.py").read_text(encoding="utf-8")
    code = "\n".join(line.split("#", 1)[0] for line in source.splitlines())
    assert "fcntl" not in code
