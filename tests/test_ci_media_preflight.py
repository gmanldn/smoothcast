"""Offline behavioural tests of the hosted media-tool preflight."""
from pathlib import Path
import importlib.util
import subprocess

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "ensure_ffmpeg_ci", Path(__file__).resolve().parents[1] / "scripts/ci/ensure_ffmpeg.py")
assert _SPEC is not None and _SPEC.loader is not None
ci = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ci)


@pytest.mark.parametrize("system,manager", [("Darwin", "brew"), ("Windows", "choco")])
def test_native_runner_installs_only_if_missing_and_checks_both(system, manager):
    tools = {manager: manager}
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == manager:
            tools.update(ffmpeg="ffmpeg", ffprobe="ffprobe")

    assert ci.ensure_host_ffmpeg(system=system, which=tools.get, run=run) == manager
    assert calls[0][0][:3] == [manager, "install", "ffmpeg"]
    assert calls[0][1] == {"check": True, "timeout": 360}
    assert calls[1:] == [
        (["ffmpeg", "-version"], {"check": True, "timeout": 15}),
        (["ffprobe", "-version"], {"check": True, "timeout": 15}),
    ]
    calls.clear()
    assert ci.ensure_host_ffmpeg(system=system, which=tools.get, run=run) == "preinstalled"
    assert len(calls) == 2


def test_partial_install_fails_closed():
    tools = {"brew": "brew", "ffmpeg": "ffmpeg"}
    with pytest.raises(RuntimeError, match="ffprobe missing"):
        ci.ensure_host_ffmpeg(system="Darwin", which=tools.get, run=lambda *a, **k: None)


def test_broken_preinstalled_probe_is_not_green():
    def run(args, **kwargs):
        if args[0] == "ffprobe":
            raise subprocess.CalledProcessError(1, args)
    with pytest.raises(subprocess.CalledProcessError):
        ci.ensure_host_ffmpeg(system="Windows", which=lambda name: name, run=run)


def test_linux_retains_existing_bounded_provisioner(monkeypatch):
    calls = []
    monkeypatch.setattr(ci, "ensure_ffmpeg", lambda **kw: "official-archive")
    assert ci.ensure_host_ffmpeg(system="Linux", which=lambda name: name,
                                 run=lambda args, **kw: calls.append(args)) == "official-archive"
    assert calls == [["ffmpeg", "-version"], ["ffprobe", "-version"]]
