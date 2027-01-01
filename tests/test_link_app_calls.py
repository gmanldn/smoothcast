"""Under Ubuntu's setuid helper the launchers accept the app's own calls and nothing else (#10498).

The app's calls are not copied here: the real code runs against a stand-in launcher that records
them, so a new or changed option fails until ``APP_CALLS`` in scripts/link_sandbox_bwrap.py has it.
"""
from __future__ import annotations

import ast
import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import catalogue_https
import link_acquisition as links
import link_sandbox_probe as probe
import link_setup
import link_ubuntu_limit
import magnet_sources
from scripts.ci import deb_link_worker, link_namespace_check
import torrent_bandwidth
import tracker_book

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import link_sandbox_bwrap as bwrap
import link_sandbox_peer as peer

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux launchers")
NAME, PAYLOAD = "film.mp4", b"SmoothCast synthetic torrent"
INFO = (b"d6:lengthi%de4:name%d:%s12:piece lengthi16384e6:pieces20:%se"
        % (len(PAYLOAD), len(NAME), NAME.encode(), hashlib.sha1(PAYLOAD, usedforsecurity=False).digest()))
IDENTITY = hashlib.sha1(INFO, usedforsecurity=False).hexdigest()
MAGNET = "magnet:?xt=urn:btih:" + IDENTITY
# Records its command, then does just enough of each tool's work for the app to go on.
STAND_IN = f"""#!{sys.executable} -IS
import json, pathlib, sys, time
if not sys.argv[0].endswith("launcher"):
    sys.exit()  # the app also asks each tool directly, without the launcher
with open(%r, "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
tool, *args = sys.argv[1:]
given = dict(arg.partition("=")[::2] for arg in args)
if tool.endswith("aria2c") and "--dir" in given:
    folder = pathlib.Path(given["--dir"])
    if "--bt-metadata-only" in given:
        (folder / "{IDENTITY}.torrent").write_bytes(b"d4:info" + {INFO!r} + b"e")
    elif (folder / "{NAME}.aria2").exists():
        (folder / "{NAME}").write_bytes({PAYLOAD!r})
    else:
        (folder / "{NAME}.aria2").write_bytes(b"half")
        time.sleep(30)
elif tool.endswith("ffprobe"):
    print('{{"streams": [{{"codec_type": "video"}}]}}')
"""


@pytest.fixture
def app(monkeypatch, tmp_path):
    """The real provider, its tools standing where the packages put them, and every call it makes."""
    log, tools = tmp_path / "calls", tmp_path / "bin"
    tools.mkdir()
    for name in ("launcher", "aria2c", "ffprobe", "curl", "yt-dlp"):
        (tools / name).write_text(STAND_IN % str(log), encoding="utf-8")
        (tools / name).chmod(0o755)
    provider = links.CommandProvider(("magnet",))
    provider.launcher, provider.search_curl = str(tools / "launcher"), str(tools / "curl")
    provider.tools = {"magnet": str(tools / "aria2c"), "youtube": None}
    provider.probe = str(tools / "ffprobe")
    policy, book = magnet_sources.Policy(tmp_path / "policy.json"), tracker_book.Book(tmp_path / "trackers.json")
    monkeypatch.setattr(magnet_sources, "Policy", lambda: policy)
    monkeypatch.setattr(tracker_book, "Book", lambda: book)
    monkeypatch.setattr(probe, "is_verified", lambda *a: True)
    monkeypatch.setattr(links.shutil, "disk_usage", lambda _path: SimpleNamespace(free=1 << 40))

    def calls():
        """What the helper would hand the launcher: the same words, with the package's own tool."""
        made = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return [["/usr/bin/" + Path(tool).name, *args] for tool, *args in made]
    return SimpleNamespace(provider=provider, policy=policy, calls=calls, stage=tmp_path)


def refused(calls):
    return [call for call in calls if not bwrap.app_call(call)]


@pytest.mark.parametrize("dht,trackers", [(True, []), (False, ["https://tracker.example.org/announce",
                                                               "udp://tracker.example.net:6969/announce"])])
def test_a_whole_magnet_download_is_accepted(app, monkeypatch, dht, trackers):
    """Metadata, download, the restart at another speed limit, and the check of the finished file."""
    app.policy.save({**magnet_sources.DEFAULT_POLICY, "dht": dht, "trackers": trackers})
    monkeypatch.setattr(torrent_bandwidth, "RELAUNCH_MIN_S", 0.0)
    control = app.stage / "job" / "payload" / (NAME + ".aria2")
    app.provider.playback_state = lambda: (  # the cast begins to struggle once the download runs
        {"throughput_bps": 1_000_000, "buffer_s": 1.0, "playback_bps": 900_000} if control.exists() else None)
    (app.stage / "job").mkdir()
    done = app.provider.acquire(links.parse_link(MAGNET), app.stage / "job", lambda _stage: None,
                                lambda *_: None, lambda: False)
    assert done.read_bytes() == PAYLOAD
    calls = app.calls()
    assert [Path(call[0]).name for call in calls] == ["aria2c"] * 3 + ["ffprobe"]
    assert "--check-integrity=false" in calls[2] and any("--bt-tracker=" in arg for arg in calls[0]) is bool(trackers)
    assert refused(calls) == []


def test_every_kind_of_web_request_is_accepted(app, monkeypatch):
    fetch = {"limit": 9, "cancelled": lambda: False, "deadline": time.monotonic() + 60}
    options = [name for name, value in inspect.signature(links._https_fetch).parameters.items()
               if value.kind is value.KEYWORD_ONLY]
    assert sorted(options) == ["etag", "max_seconds", "redirects", "user_agent"], "add the new one to this test"
    for agent in (None, catalogue_https.USER_AGENT):
        for etag in (None, "", 'W/"a=b"'):
            links._https_fetch(app.provider.launcher, app.provider.search_curl, "https://example.org/a?b=c", **fetch,
                               user_agent=agent, etag=etag, max_seconds=20, redirects=0)
    monkeypatch.setattr(links.find_extras, "refresh_in_background", lambda get: get("https://example.org/", 9))
    app.provider.refresh_daily()
    assert len(app.calls()) == 7 and refused(app.calls()) == []


def test_every_version_check_is_accepted(app, monkeypatch, capsys):
    monkeypatch.setattr(links, "CommandProvider", lambda *a: app.provider)
    links.diagnostics_main(["--tools-only"])
    monkeypatch.setattr(probe, "is_verified", lambda *a: False)
    monkeypatch.setattr(probe, "qualify", lambda *a, **k: SimpleNamespace(verified=True))
    monkeypatch.setattr(probe, "save", lambda *a: True)
    monkeypatch.setattr(link_setup.link_provision, "is_peer_launcher", lambda _launcher: True)
    assert link_setup._qualify_builtin(app.provider, app.provider.launcher, require_peer=True)[0]
    made = app.calls()
    assert {tuple(call) for call in made} == set(map(tuple, bwrap.VERSION_CALLS)) and refused(made) == []


def test_the_isolation_test_is_accepted_as_the_helper_passes_it_on(tmp_path):
    wrapper = tmp_path / "wrapper"
    wrapper.write_text(f"#!/bin/sh\nexec {link_ubuntu_limit.HELPER} peer \"$@\"\n", encoding="ascii")
    _, word, data = probe._test_command(str(wrapper), "", {"test": "peer"})
    assert word == "isolation-test"  # the helper then names the interpreter and the file
    real = [sys.executable, "-I", str(ROOT / "scripts" / "link_isolation_test.py"), data]
    assert bwrap.app_call(real)
    for wrong in ([*real, "x"], real[:3], [real[0], "-c", *real[2:]], [real[0], *real[2:]],
                  [*real[:2], str(tmp_path / "link_isolation_test.py"), data], ["/usr/bin/python3x", *real[1:]]):
        assert not bwrap.app_call(wrong), wrong


def test_the_hosted_checks_use_the_apps_own_calls():
    made = [*deb_link_worker.local_calls(Path("/stage")), *link_namespace_check.real_calls(Path("/stage"))]
    assert len(made) >= 5 and refused(made) == []


def test_no_other_code_starts_a_launcher():
    """A new caller has to be added above, so that its options are seen."""
    found = set()
    for path in (ROOT / "src").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for outer in ast.walk(tree):
            if isinstance(outer, ast.FunctionDef):
                for node in ast.walk(outer):
                    if isinstance(node, ast.List) and len(node.elts) > 1:
                        first = node.elts[0]
                        first = first.args[0] if isinstance(first, ast.Call) and first.args else first
                        if "launcher" in (getattr(first, "id", ""), getattr(first, "attr", "")):
                            found.add(f"{path.stem}.{outer.name}")
    assert found == {"link_acquisition._https_fetch", "link_acquisition._run", "link_acquisition._verify_media",
                     "link_acquisition.diagnostics_main", "link_setup._qualify_builtin", "link_sandbox_probe._test_command",
                     "link_acquisition._youtube_search_command"}  # yt-dlp: the helper does not have it


ARIA2 = next(call for call in deb_link_worker.local_calls(Path("/stage")) if call[0].endswith("aria2c"))
PROBE = next(call for call in deb_link_worker.local_calls(Path("/stage")) if call[0].endswith("ffprobe"))
FETCH = next(call for call in link_namespace_check.real_calls(Path("/stage")) if "--max-time" in call)
HOOK = "on-download-start=/stage/hook"


def changed(call, old, *new):
    at = call.index(old)
    return [*call[:at], *new, *call[at + 1:]]


@pytest.mark.parametrize("call", [
    # A hook: whole, shortened, as two words, after the last option, or inside another option's value.
    *([*ARIA2[:2], *words, *ARIA2[2:]] for words in (
        ["--" + HOOK], ["--on-bt-download-complete=/stage/hook"], ["--on-download-star=/stage/hook"],
        ["--on-download-start", "/stage/hook"], ["--dir=/stage\n" + HOOK], ["--dht-file-path=/stage/d\n" + HOOK])),
    changed(ARIA2, "--dir=/stage", "--dir=/stage\n" + HOOK), changed(ARIA2, "--", "--", "--" + HOOK),
    changed(ARIA2, ARIA2[-1], ARIA2[-1] + "\n" + HOOK + "\n.torrent"),
    # aria2c's configuration file: asked for, or no longer kept out.
    [*ARIA2[:2], "--conf-path=/stage/aria2.conf", *ARIA2[2:]], [ARIA2[0], *ARIA2[2:]],
    changed(ARIA2, "--no-conf=true", "--no-conf=false"), [*ARIA2[:2], "--no-conf=false", *ARIA2[2:]],
    changed(ARIA2, "--no-conf=true", "--no-conf"), changed(ARIA2, "--no-conf=true", "--no-con=true"),
    # Ordinary options in a form the app does not use.
    [*ARIA2[:2], "-d/stage", *ARIA2[2:]], changed(ARIA2, "--dir=/stage", "--dir", "/stage"),
    changed(ARIA2, "--enable-rpc=false", "--enable-rpc=true"), [*ARIA2[:-1], "http://example.org/x"],
    [*ARIA2[:-1], "-i/stage/list"], [*ARIA2, "https://example.org/x"], ARIA2[:-2], ARIA2[:-1], ARIA2[:1],
    [ARIA2[0], "--version", "--" + HOOK], [ARIA2[0], "-v"], [ARIA2[0], "--versio"],
    # curl: a configuration file, files read through @, shortened or joined options.
    [FETCH[0], *FETCH[2:]], [FETCH[0], FETCH[2], FETCH[1], *FETCH[3:]], [*FETCH[:2], "--config", "/stage/c", *FETCH[2:]],
    [*FETCH[:2], "-K/stage/c", *FETCH[2:]], [*FETCH[:2], "--header", "@/stage/h", *FETCH[2:]],
    [*FETCH[:2], "--write-out", "@/stage/w", *FETCH[2:]], [*FETCH[:2], "--output", "/stage/o", *FETCH[2:]],
    [*FETCH[:2], "--write-out", "%output{/stage/o}", *FETCH[2:]], changed(FETCH, "--silent", "--sil"),
    changed(FETCH, "--silent", "-s"), changed(FETCH, "--silent", "--silent", "--silent"),
    changed(FETCH, "--silent", "--silent="), changed(FETCH, "--max-time", "--max-time="),
    [*FETCH[:-1], "file:///etc/passwd"], [*FETCH[:-1], "@/stage/urls"], [*FETCH, "https://example.org/"],
    [FETCH[0], "--disable", "--version"], FETCH[:-3] + FETCH[-1:],
    # ffprobe: another program's output file, a filter, a network address, a name that reads as an option.
    [*PROBE[:1], "-o", "/stage/o", *PROBE[1:]], [*PROBE[:-1], "-f", "lavfi", PROBE[-1]], [*PROBE[:-1], "-i"],
    [*PROBE[:-1], "https://example.org/"], [PROBE[0], *PROBE[3:]], changed(PROBE, "file,pipe", "file,http,tcp"),
    [PROBE[0], "-version", "-i"], PROBE[:-1], [PROBE[0]],
    # Other programs, however they are named.
    ["/usr/bin/yt-dlp", "--version"], ["/bin/sh", "-c", "id"], ["aria2c", "--version"], [sys.executable, "-c", "1"],
])
def test_anything_else_is_refused_before_a_program_starts(monkeypatch, capsys, tmp_path, call):
    assert not bwrap.app_call(call)
    for module in (bwrap, peer):
        monkeypatch.setattr(module, "in_one_user_namespace", lambda: True)
        monkeypatch.setattr(module, "staging_folder", lambda argv, home: (tmp_path, argv))
        monkeypatch.setattr(module.shutil, "which", lambda *a, **k: "/usr/bin/true")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    for name in ("Popen", "run", "check_output"):
        monkeypatch.setattr(subprocess, name, lambda *a, **k: pytest.fail("a program was started"))
    monkeypatch.setattr(bwrap.link_egress, "EgressProxy", lambda *a: pytest.fail("the network was opened"))
    assert bwrap.main(list(call)) == 2 == peer.main(list(call))
    assert capsys.readouterr().err.count("refused: not a call SmoothCast makes\n") == 2


@pytest.mark.parametrize("euid,nested", [(1000, False), (1000, True), (0, False)])
def test_an_installation_without_the_helper_may_still_run_anything(monkeypatch, euid, nested):
    monkeypatch.setattr(os, "geteuid", lambda: euid)
    monkeypatch.setattr(bwrap, "in_one_user_namespace", lambda: nested)
    assert not bwrap.foreign_call(["/home/someone/bin/yt-dlp", "--anything"])
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(bwrap, "in_one_user_namespace", lambda: True)
    assert bwrap.foreign_call(["/home/someone/bin/yt-dlp", "--anything"])
