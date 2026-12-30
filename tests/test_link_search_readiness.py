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


@pytest.mark.skipif(sys.platform == "win32", reason="link-tool isolation qualification is Linux-only")
def test_external_youtube_duration_needs_exact_qualified_worker_but_not_guest_search(monkeypatch, tmp_path):
    from headless_external import ExternalPlayback

    provider, tools = _provider(monkeypatch, tmp_path, kinds=())
    video = "dQw4w9WgXcQ"
    calls = []
    rows = [{"id": video, "duration": 212}]

    def lookup(launcher, tool, query, cancelled, *, exact_video):
        calls.append((launcher, tool, query, exact_video))
        assert not cancelled()
        return rows

    monkeypatch.setattr(links, "_youtube_search_command", lookup)
    assert provider.youtube_duration(video, lambda: False) is None
    assert calls == []
    assert probe.save(provider.launcher, _good(), {"yt-dlp": tools["yt-dlp"]})
    assert not provider.search_available()
    assert not provider.capabilities()["youtube"]

    pending = []
    model = ExternalPlayback(provider=lambda: provider,
                             submit=lambda work, done: pending.append((work, done)) or True)
    model.observe("TV", {"player_state": "PAUSED", "display_name": "YouTube",
                         "content_id": video, "current_time": 61}, ours=False)
    assert model.snapshot()["duration"] is None
    work, done = pending.pop()
    work()
    done()

    snap = model.snapshot()
    assert snap["duration_label"] == "3:32 (estimated)"
    assert snap["position"] == 61 and not snap["can_seek"]
    assert calls == [(provider.launcher, tools["yt-dlp"], video, True)]
    with pytest.raises(links.LinkError):
        provider.search_youtube("guest query", lambda: False)

    rows[:] = [{"id": "abcdefghijk", "duration": 212}]
    assert provider.youtube_duration(video, lambda: False) is None
    assert provider.youtube_duration("https://elsewhere.invalid/video", lambda: False) is None
    assert provider.youtube_duration(video, lambda: True) is None
    assert len(calls) == 2
    Path(tools["yt-dlp"]).write_text("unqualified replacement")
    assert provider.youtube_duration(video, lambda: False) is None
    assert len(calls) == 2


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux service executable discovery")
def test_linux_service_discovers_installed_youtube_without_activated_path(monkeypatch, tmp_path):
    prefix = tmp_path / "installed" / ".venv"
    bin_dir = prefix / "bin"
    bin_dir.mkdir(parents=True)
    youtube = bin_dir / "yt-dlp"
    youtube.write_text("#!/bin/sh\n", encoding="utf-8")
    youtube.chmod(0o700)
    monkeypatch.setattr(links.sys, "prefix", str(prefix))
    monkeypatch.setattr(links.sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(links.sys, "executable", str(bin_dir / "python"))
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    provider = links.CommandProvider(("youtube",))
    assert provider.tools["youtube"] == str(youtube)
    assert not provider.search_available()  # discovery is not qualification

    # Explicit custom sandbox owners retain their existing tool selection.
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", str(tmp_path / "custom"))
    assert links.CommandProvider(("youtube",)).tools["youtube"] is None
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX")
    youtube.unlink()
    assert links.CommandProvider(("youtube",)).tools["youtube"] is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bundled peer launcher is Linux-only")
def test_peer_receipt_requires_extra_checks_and_qualifies_aria2c(monkeypatch, tmp_path):
    provider, tools = _provider(monkeypatch, tmp_path)
    Path(provider.launcher).write_text("#!/bin/sh\n" + link_setup.link_provision._PEER_MARKER)
    monkeypatch.setattr(link_setup.link_provision, "is_peer_launcher", lambda launcher: True)
    assert probe.save(provider.launcher, _good(), {
        name: tools[name] for name in ("yt-dlp", "curl", "aria2c", "ffprobe")
    })
    assert not provider.capabilities()["magnet"], "generic receipt is insufficient for UDP peers"
    good = _good()
    good.checks.update(dict.fromkeys(probe.PEER_CHECKS, "pass"))
    monkeypatch.setattr(probe, "qualify", lambda *a, **k: good)
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        assert Path(kwargs["cwd"]).name.startswith("smoothcast-engine-check-")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(link_setup.subprocess, "run", run)
    assert link_setup._qualify_builtin(provider, provider.launcher)[0]
    assert any(command[1] == tools["aria2c"] for command in calls)
    assert provider.capabilities()["magnet"]
    provider.kinds = frozenset(("youtube",))
    assert not provider.capabilities()["magnet"]
    provider.kinds = frozenset(("youtube", "magnet"))
    Path(tools["aria2c"]).write_text("different engine")
    assert not provider.capabilities()["magnet"]
    assert provider.magnet_search_available(), "search remains independent of peer acquisition"
    monkeypatch.setattr(link_setup.link_provision, "is_peer_launcher", lambda launcher: False)
    assert not provider.magnet_search_available(), "stale peer policy must not remain trusted"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bundled peer launcher is Linux-only")
def test_explicit_peer_setup_does_not_succeed_on_search_only_receipt(monkeypatch, tmp_path):
    provider, tools = _provider(monkeypatch, tmp_path)
    Path(provider.launcher).write_text("#!/bin/sh\n" + link_setup.link_provision._PEER_MARKER)
    monkeypatch.setattr(link_setup.link_provision, "is_peer_launcher", lambda launcher: True)
    good = _good()
    good.checks.update(dict.fromkeys(probe.PEER_CHECKS, "pass"))
    monkeypatch.setattr(probe, "qualify", lambda *a, **k: good)
    monkeypatch.setattr(link_setup.subprocess, "run", lambda command, **kw:
                        SimpleNamespace(returncode=int(command[1] == tools["aria2c"])))
    ok, detail = link_setup._qualify_builtin(provider, provider.launcher, require_peer=True)
    assert not ok and "aria2c" in detail
    assert provider.magnet_search_available() and not provider.capabilities()["magnet"]
    monkeypatch.setattr(link_setup.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    ok, detail = link_setup._qualify_builtin(provider, provider.launcher, require_peer=True)
    assert ok and "BitTorrent worker qualified" in detail
    assert provider.capabilities()["magnet"]


def test_explicit_peer_setup_preserves_custom_launcher(monkeypatch):
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", "/custom")
    monkeypatch.setattr(link_setup.link_provision, "install",
                        lambda **kw: pytest.fail("custom launcher must not be replaced"))
    assert not link_setup.setup_and_qualify(peer=True)[0]

@pytest.mark.parametrize("missing", [
    ("aria2c",), ("curl",), ("ffprobe",), ("aria2c", "curl"),
    ("aria2c", "ffprobe"), ("curl", "ffprobe"), ("aria2c", "curl", "ffprobe"),
])
def test_peer_setup_preflight_preserves_existing_isolation(monkeypatch, tmp_path, capsys, missing):
    import json

    provider, _tools = _provider(monkeypatch, tmp_path)
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    wrapper = Path(provider.launcher)
    original = wrapper.read_bytes()
    receipt = tmp_path / "receipt.json"
    receipt.write_bytes(b"existing HTTP receipt")
    if "aria2c" in missing:
        provider.tools["magnet"] = None
    if "curl" in missing:
        provider.search_curl = None
    if "ffprobe" in missing:
        provider.probe = None
    monkeypatch.setattr(links, "CommandProvider", lambda *a, **kw: provider)
    # The Linux setup, on any test host: elsewhere the installer itself refuses first.
    monkeypatch.setattr(link_setup.link_provision, "unsupported_platform", lambda: "")
    monkeypatch.setattr(link_setup.link_provision, "install",
                        lambda **kw: pytest.fail("must not replace existing launcher"))
    monkeypatch.setattr(probe, "qualify",
                        lambda *a, **kw: pytest.fail("must not start qualification"))
    monkeypatch.setattr(links.subprocess, "run",
                        lambda *a, **kw: pytest.fail("must not run native tools"))
    ok, detail = link_setup.setup_and_qualify(peer=True)
    assert not ok and all(name in detail for name in missing)
    assert links.diagnostics_main(["--setup-peer"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report == {"setup": "missing_peer_engines", "repair": detail}
    assert wrapper.read_bytes() == original
    assert receipt.read_bytes() == b"existing HTTP receipt"


def test_peer_engine_preflight_does_not_require_youtube(monkeypatch, tmp_path):
    provider, _tools = _provider(monkeypatch, tmp_path)
    provider.tools["youtube"] = None
    assert links.peer_engine_preflight(provider) == ""
