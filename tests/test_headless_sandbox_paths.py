"""Short private IPC addresses must not fall back to the real daemon."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import headless_e2e as e2e  # noqa: E402
import ipc_platform  # noqa: E402

@pytest.mark.skipif(os.name == "nt", reason="POSIX AF_UNIX address limit")
def test_long_configured_temp_gets_a_private_short_endpoint(tmp_path, monkeypatch):
    long_root = tmp_path / ("x" * 100)
    long_root.mkdir()
    monkeypatch.setattr(e2e.temp_base, "configured_temp", lambda: long_root)
    sandbox = e2e.Sandbox()
    try:
        assert len(os.fsencode(sandbox.socket_path)) <= 100
        assert ipc_platform.default_endpoint_path(sandbox.env()) == sandbox.socket_path
        assert not list(long_root.iterdir())
        assert sandbox.root.stat().st_mode & 0o077 == 0
    finally:
        sandbox.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX AF_UNIX address limit")
def test_short_configured_temp_is_preserved(short_ipc_path, monkeypatch):
    monkeypatch.setattr(e2e.temp_base, "configured_temp", lambda: short_ipc_path)
    sandbox = e2e.Sandbox()
    try:
        assert sandbox.root.parent == short_ipc_path
        assert ipc_platform.default_endpoint_path(sandbox.env()) == sandbox.socket_path
    finally:
        sandbox.close()
