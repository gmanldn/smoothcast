"""``--help`` prints how to use SmoothCast and does nothing else.

It used to fall through to an ordinary start, which on a new computer is a full install.
Every step that could install, stop or start something is replaced by one that fails the test.
"""
from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "claude_hooks"))
import block_gui_launch


class Forbidden:
    """Stands in for a module: touching anything in it is a failure."""

    def __init__(self, name: str) -> None:
        self.__dict__["_name"] = name

    def __getattr__(self, attribute: str):
        raise AssertionError(f"--help reached {self._name}.{attribute}")


def refuse(what: str):
    def stop(*_args, **_kwargs):
        raise AssertionError(f"--help reached {what}")
    return stop


@pytest.fixture
def sealed(monkeypatch, tmp_path):
    """No process, connection or launcher module can be used; the home folder is empty."""
    for name in ("launch", "fresh_start", "operator_install", "install_location", "first_install", "explicit_launch",
                 "portable_cache", "installed_update", "checkout_refresh", "bootstrap", "daemon_launch",
                 "browser_open", "sc_core_daemon"):
        monkeypatch.setitem(sys.modules, name, Forbidden(name))
    for name in ("Popen", "run", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, refuse(f"subprocess.{name}"))
    for name in ("system", "execv", "execve", "execvpe", "kill"):
        monkeypatch.setattr(os, name, refuse(f"os.{name}"))
    monkeypatch.setattr(socket.socket, "connect", refuse("socket.connect"))
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)   # as on a person's own computer
    return tmp_path


def launcher(monkeypatch):
    spec = importlib.util.spec_from_file_location("help_entry", ROOT / "sc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ("_bootstrap", "_install_desktop", "_installed_root", "_missing_registered_root", "_launch_installed",
                 "_run_portable_cache", "_wait_install_idle"):
        monkeypatch.setattr(module, name, refuse(name))
    return module


@pytest.mark.parametrize("args", [["--help"], ["-h"], ["--clean", "--help"], ["--portable", "-h"], ["--web-daemon", "--help"]])
def test_the_launcher_prints_usage_and_touches_nothing(sealed, monkeypatch, capsys, args):
    assert launcher(monkeypatch).main(args) == 0
    said = capsys.readouterr()
    assert "Usage: python3 sc.py" in said.out and "--clean" in said.out and "the first start installs it" in said.out
    assert not said.err and not list(sealed.iterdir())


def test_the_seal_itself_catches_an_ordinary_start(sealed, monkeypatch):
    with pytest.raises(AssertionError, match="--help reached"):
        launcher(monkeypatch).main([])


@pytest.mark.parametrize("args", [["--help"], ["-h"], ["--web", "--help"]])
def test_the_installed_command_prints_usage_and_starts_nothing(sealed, monkeypatch, capsys, args):
    import cli
    monkeypatch.setattr(sys, "argv", ["smoothcast", *args])
    assert cli.main() == 0
    said = capsys.readouterr().out
    assert "Usage: smoothcast" in said and "installs it" not in said
    assert not list(sealed.iterdir())


def test_the_direct_launcher_only_prints(tmp_path):
    """setup/launch.py is one of the scripts the safety hook lets agents run with --help."""
    env = {**os.environ, "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)}
    env.pop("SMOOTHCAST_TEST_CONTEXT", None)
    seal = ("import sys; sys.path.insert(0, sys.argv.pop(1)); import launch;"
            "launch.ensure_single_instance = launch.runtime_environment = launch.python_path = None;"
            "launch.daemon_default = None; raise SystemExit(launch.main(sys.argv[1:]))")
    done = subprocess.run([sys.executable, "-B", "-c", seal, str(ROOT / "setup"), "--help"], env=env,
                          capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    assert "Usage: smoothcast" in done.stdout and not list(tmp_path.iterdir())


@pytest.mark.parametrize("flag", ["--help", "-h"])
@pytest.mark.parametrize("command", ["python3 sc.py", "./sc.py", "smoothcast", "python3 setup/launch.py"])
def test_the_safety_hook_allows_exactly_these(command, flag):
    assert block_gui_launch.decide(f"{command} {flag}") is None
    assert block_gui_launch.decide(command) is not None
