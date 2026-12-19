import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import launch  # noqa: E402


def test_core_flag_runs_the_gtk_free_daemon_without_touching_gui_startup(monkeypatch):
    calls = []
    monkeypatch.setattr(launch.subprocess, "call", lambda cmd, **kw: calls.append(cmd) or 0)
    monkeypatch.setattr(launch, "ensure_single_instance",
                        lambda *a, **k: pytest.fail("--core must not start or join a GUI"))
    assert launch.main(["--core"]) == 0
    assert calls == [[sys.executable, str(ROOT / "src" / "sc_core_daemon.py")]]


def test_launcher_treats_core_as_a_runtime_free_query(monkeypatch):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    import importlib
    sc = importlib.import_module("sc")
    assert sc._headless(["--core"]) is True
    assert sc._headless([]) is False
