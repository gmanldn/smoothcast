"""Regression coverage for independent, qualified external search (#588)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from types import SimpleNamespace

import link_acquisition as links
import link_sandbox_probe as probe
import link_setup


def _provider(monkeypatch, tmp_path, kinds=("youtube", "magnet")):
    tools = {}
    for name in ("yt-dlp", "curl", "aria2c", "ffprobe", "launcher"):
        path = tmp_path / name
        path.write_text(name)
        path.chmod(0o700)
        tools[name] = str(path)
    monkeypatch.setattr(links.shutil, "which", lambda name: tools.get(name))
    monkeypatch.setattr(links.media_tools, "find_media_tool", lambda name: tools.get(name))
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "receipt.json")
    return links.CommandProvider(kinds, launcher=tools["launcher"]), tools


def _good():
    return probe.Qualification(True, {name: "pass" for name in probe.CHECKS}, "")


@pytest.mark.skipif(sys.platform == "win32", reason="link-tool isolation qualification is Linux-only")
def test_search_independent_of_download_engine_and_probe(monkeypatch, tmp_path):
    provider, tools = _provider(monkeypatch, tmp_path)
    assert not provider.search_available() and not provider.magnet_search_available()
    assert probe.save(provider.launcher, _good(),
                      {name: tools[name] for name in ("yt-dlp", "curl")})
    assert provider.search_available() and provider.magnet_search_available()
    assert provider.capabilities() == {"youtube": False, "magnet": False}
    provider.kinds = frozenset(("youtube",))
    assert not provider.magnet_search_available()
    Path(tools["yt-dlp"]).unlink()
    assert not provider.search_available()
    assert not probe.is_verified(provider.launcher, {"unknown": tools["yt-dlp"]})


@pytest.mark.skipif(sys.platform == "win32", reason="link-tool isolation qualification is Linux-only")
def test_builtin_qualification_binds_only_successful_tools(monkeypatch, tmp_path):
    provider, tools = _provider(monkeypatch, tmp_path)
    monkeypatch.setattr(probe, "qualify", lambda *a, **k: _good())
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["cwd"] != str(Path.home())
        return SimpleNamespace(returncode=1 if command[1] == tools["yt-dlp"] else 0)

    monkeypatch.setattr(link_setup.subprocess, "run", run)
    assert link_setup._qualify_builtin(provider, provider.launcher)[0]
    assert not provider.search_available() and provider.magnet_search_available()
    assert not provider.capabilities()["magnet"]
    assert all(tools["aria2c"] not in command for command in calls)


def test_custom_launcher_and_disabled_providers_never_auto_install(monkeypatch, tmp_path):
    provider, _tools = _provider(monkeypatch, tmp_path)
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", provider.launcher)
    monkeypatch.setattr(link_setup.link_provision, "install",
                        lambda: (_ for _ in ()).throw(AssertionError("unexpected install")))
    assert not link_setup.prepare_room(provider)[0]
    provider.kinds = frozenset()
    assert not link_setup.prepare_room(provider)[0]
