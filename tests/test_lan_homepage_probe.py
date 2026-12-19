"""The explicit native probe must never run actual wget in the test suite."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "check_lan_homepage", Path(__file__).resolve().parents[1] / "scripts/check_lan_homepage.py")
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


@pytest.mark.parametrize("code, body, expected", [
    (0, b"<title>SmoothCast</title>", 0),
    (0, b"<title>Unrelated server</title>", 1),
    (4, b"<title>SmoothCast</title>", 1),
])
def test_native_probe_requires_portless_homepage(monkeypatch, code, body, expected):
    monkeypatch.setattr(probe.shutil, "which", lambda name: name)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert kwargs["timeout"] == 15
        return SimpleNamespace(returncode=code, stdout=body)

    monkeypatch.setattr(probe.subprocess, "run", run)
    assert probe.main() == expected
    assert calls == [["wget", "--no-proxy", "--timeout=5", "--tries=1", "--max-redirect=1",
                      "-qO-", "http://smoothcast.local/"]]


def test_missing_wget_is_not_success(monkeypatch):
    monkeypatch.setattr(probe.shutil, "which", lambda _: None)
    assert probe.main() == 2
