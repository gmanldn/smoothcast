"""Installed YouTube pipeline regression; never contacts YouTube or a receiver.

The controlled lane uses a local launcher and explicitly mocks the isolation
attack verdict. The native lane runs the actual bundled bubblewrap launcher.
Both execute the real console process, qualification receipt, HTTP, job worker
and ffprobe; only the remote video's content is represented by a local fixture.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import venv

import pytest

import headless_links
import link_acquisition as links
import link_provision
import link_sandbox_probe as probe
import link_setup
from config_defaults import DEFAULTS
from test_link_acquisition import _wait_for
from test_portal import PortalRig, decode, login

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="installed Linux service regression")

GOOD = "abcdefghijk"
BAD = "abcdefghijl"
FIXTURE = r"""
import json, pathlib, sys, wave
import fixture_youtube

args = sys.argv[1:]
if args == ["--version"]:
    print(fixture_youtube.VERSION)
    sys.exit(0)
assert "--ignore-config" in args and "--no-cookies" in args
assert "--no-cookies-from-browser" in args
assert args[-2] == "--"
if "--dump-json" in args:
    assert "--skip-download" in args
    assert args[-1] in ("ytsearch30:fixture video",
                         "https://www.youtube.com/watch?v=abcdefghijk")
    print(json.dumps({"id": "abcdefghijk", "title": "Fixture video",
                      "channel": "Local test", "duration": 90}))
else:
    assert "--no-playlist" in args and "--max-filesize" in args
    assert args[-1] in ("https://www.youtube.com/watch?v=abcdefghijk",
                         "https://www.youtube.com/watch?v=abcdefghijl")
    if args[-1].endswith("abcdefghijl"):
        pathlib.Path("bad.wav").write_bytes(b"not a media container")
    else:
        with wave.open("fixture.wav", "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"\x00\x00" * 800)
        print("SC_PROGRESS 1644 1644", flush=True)
"""


@pytest.mark.parametrize("native", [False, True], ids=["controlled", "bubblewrap"])
def test_installed_youtube_default_qualification_to_verified_room_queue(tmp_path, monkeypatch, native):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        pytest.skip("requires real ffprobe for media verification")
    if native:
        if not shutil.which("bwrap"):
            pytest.skip("requires native bubblewrap")
        result = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-net", "true"],
                                capture_output=True, timeout=20)
        if result.returncode:
            pytest.skip("host cannot create bubblewrap namespaces")
        if not probe.lan_address():
            pytest.skip("full isolation qualification requires a private LAN listener")

    home = tmp_path / "home"
    home.mkdir()
    prefix = home / "smoothcast" / ".venv"
    # Keep the copied-interpreter case in the controlled lane. Native Linux
    # installations use symlinks (python -m venv); exercise that exact layout.
    venv.EnvBuilder(with_pip=False, symlinks=native).create(prefix)
    python = prefix / "bin" / "python"
    runtime_prefix, base_prefix, purelib = subprocess.check_output(
        [str(python), "-c",
         "import sys, sysconfig; print(sys.prefix); print(sys.base_prefix); "
         "print(sysconfig.get_path('purelib'))"],
        text=True, timeout=10).splitlines()
    assert Path(runtime_prefix) == prefix and runtime_prefix != base_prefix
    library = Path(purelib)
    (library / "fixture_youtube.py").write_text("VERSION = 'fixture-1'\n", encoding="utf-8")
    tool = prefix / "bin" / "yt-dlp"
    tool.write_text(f"#!{python}\n" + FIXTURE, encoding="utf-8")
    tool.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(
        part for part in os.environ.get("PATH", "").split(os.pathsep)
        if part and part != str(python.parent)))
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(sys, "prefix", runtime_prefix)
    monkeypatch.setattr(sys, "base_prefix", base_prefix)
    wrapper = tmp_path / "launcher"
    monkeypatch.setattr(link_provision, "wrapper_path", lambda: wrapper)
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "qualification.json")
    if not native:
        # This lane deliberately substitutes the isolation verdict ONLY.
        # Actual engine execution, receipt checks and room HTTP are unchanged.
        wrapper.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
        wrapper.chmod(0o700)
        monkeypatch.setattr(link_provision, "install", lambda: (True, str(wrapper)))
        monkeypatch.setattr(link_provision, "default_launcher", lambda: str(wrapper))
        monkeypatch.setattr(probe, "qualify", lambda *a, **kw: probe.Qualification(
            True, {name: "pass" for name in probe.CHECKS}, "controlled fixture"))

    # Tiny fixture: the actual filesystem quota is exercised in separate tests.
    # Avoid requiring multi-GiB of host free space merely to deliver a 1.6 KiB WAV.
    monkeypatch.setattr(links, "MAX_BYTES", 1024**2)
    monkeypatch.setattr(links, "FREE_RESERVE", 1024**2)
    assert DEFAULTS["portal_link_youtube"] is True
    cfg = {**DEFAULTS, "portal_link_magnet": False}
    rig = PortalRig()
    pending, logged = [], []
    attached = headless_links.DaemonLinks(
        rig.server, tmp_path / "uploads", cfg,
        prepare=link_setup.prepare_room,
        spawn=lambda name, work: pending.append((name, work)),
        log=logged.append)
    try:
        attached.attach()
        provider = attached.provider
        assert provider.tools["youtube"] == str(tool)
        assert not provider.capabilities()["youtube"]
        jobs = rig.server.link_jobs
        _, joined, cookie = login(rig)
        auth = dict(cookie=cookie, csrf=joined["csrf"], origin="http://" + rig.host)
        body = {"url": f"https://youtu.be/{GOOD}", "request_id": "first"}
        # #10581: before qualification the link waits as one row and nothing runs.
        status, response, _ = rig.request("POST", "/api/link-jobs", body, **auth)
        assert status == 202 and decode(response)["message"].startswith("Saved in Up Next. Waiting")
        waiting = decode(response)["id"]
        assert [row["stage"] for row in jobs.snapshot()] == ["blocked"] and jobs._worker is None

        # Complete the actual automatic background qualification, no setup click.
        [(name, work)] = pending
        assert name == "room-search-qualification"
        work()
        assert provider.search_available(), logged
        assert provider.capabilities() == {"youtube": True, "magnet": False}, logged
        assert probe.is_verified(provider.launcher, {"yt-dlp": str(tool), "ffprobe": ffprobe})
        assert rig.server.link_jobs is jobs
        assert provider.youtube_duration(GOOD, lambda: False) == 90
        status, response, _ = rig.request("POST", "/api/search/youtube",
                                          {"q": "fixture video"}, **auth)
        assert status == 200
        results = decode(response)["results"]
        # The page never contacts YouTube: thumbnails are private local receipts.
        assert re.fullmatch(r"/api/external/artwork\?token=[0-9a-f]{32}", results[0].pop("thumb"))
        assert results == [
            {"id": GOOD, "title": "Fixture video", "channel": "Local test", "duration": 90}]
        assert rig.request("POST", "/api/link-jobs", body, origin=auth["origin"])[0] == 403
        status, response, _ = rig.request("POST", "/api/link-jobs", body, **auth)
        assert status == 202
        job_id = decode(response)["id"]
        assert job_id == waiting    # the same row, started by the qualified worker
        assert decode(rig.request("POST", "/api/link-jobs", body, **auth)[1])["id"] == job_id
        _wait_for(lambda: any(row["id"] == job_id and row["stage"] in links.TERMINAL
                              for row in jobs.snapshot()))
        row = next(row for row in jobs.snapshot() if row["id"] == job_id)
        assert row["stage"] == "ready", row
        deliveries = [payload for action, payload in rig.calls if action == "queue_add"]
        assert len(deliveries) == 1
        assert Path(deliveries[0]["path"]).read_bytes().startswith(b"RIFF")
        assert deliveries[0]["_portal_source"] == "link"

        status, response, _ = rig.request("POST", "/api/link-jobs",
            {**body, "url": f"https://youtu.be/{BAD}", "request_id": "invalid-media"}, **auth)
        assert status == 202
        invalid_id = decode(response)["id"]
        _wait_for(lambda: any(row["id"] == invalid_id and row["stage"] in links.TERMINAL
                              for row in jobs.snapshot()))
        invalid = next(row for row in jobs.snapshot() if row["id"] == invalid_id)
        assert invalid["stage"] == "failed", invalid
        assert len([1 for action, _ in rig.calls if action == "queue_add"]) == 1

        # Explicit owner opt-out and executable replacement still fail closed.
        disabled = links.CommandProvider((), launcher=provider.launcher)
        assert not disabled.search_available() and not disabled.capabilities()["youtube"]
        tool.write_text(tool.read_text(encoding="utf-8") + "\n# replacement\n", encoding="utf-8")
        assert not provider.search_available() and not provider.capabilities()["youtube"]
        status, response, _ = rig.request("POST", "/api/link-jobs",
                                          {**body, "request_id": "replaced-worker"}, **auth)
        held = next(row for row in jobs.snapshot() if row["id"] == decode(response)["id"])
        assert status == 202 and held["stage"] == "blocked" and jobs._worker is None
        assert len([1 for action, _ in rig.calls if action == "queue_add"]) == 1
        assert not any(action in {"cast", "play", "play_now"} for action, _ in rig.calls)
    finally:
        attached.close()
        rig.close()
