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
from pathlib import Path, PurePosixPath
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
YTDLP = "/usr/lib/smoothcast/yt-dlp"
PACKAGED = {"yt-dlp": YTDLP}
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
elif tool.endswith("yt-dlp") and "--max-filesize" in args:
    film = pathlib.Path("{NAME}")
    if not film.with_suffix(".part").exists():
        film.with_suffix(".part").write_bytes(b"half")
        time.sleep(30)
    film.write_bytes({PAYLOAD!r})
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
        return [[PACKAGED.get(Path(tool).name, "/usr/bin/" + Path(tool).name), *args] for tool, *args in made]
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
    # Measured in #10581: 64 about doubles a download from slow peers, and 128 let a burst past the cast's limit.
    checked = next(call for call in deb_link_worker.local_calls(Path("/stage")) if call[0].endswith("aria2c"))
    for call in (*calls[:3], checked):
        assert [arg for arg in call if arg.startswith("--bt-max-peers=")] == ["--bt-max-peers=64"]


@pytest.fixture(params=["", "/usr/bin/qjs", "/usr/lib/smoothcast/qjs"], ids=["no JavaScript", "system QuickJS", "own QuickJS"])
def youtube(app, monkeypatch, request):
    """The same, as the package runs it: its own yt-dlp beside the app."""
    monkeypatch.setattr(links.frozen_runtime, "is_frozen", lambda: True)
    monkeypatch.setattr(sys, "executable", str(app.stage / "bin" / "SmoothCast"))
    real = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: request.param == str(path) if path.name == "qjs" else real(path))
    own = request.param if "smoothcast" in request.param else None
    monkeypatch.setattr(links.frozen_runtime, "bundled_program", lambda name: own if name == "qjs" else None)
    app.provider.kinds = ("youtube",)
    app.provider.tools = {"magnet": None, "youtube": str(app.stage / "bin" / "yt-dlp")}
    return app


def test_every_youtube_call_is_accepted(youtube, monkeypatch, request):
    """Search and its further pages, one video (also for captions and length), and a whole download
    with the restart at another speed limit."""
    provider, now = youtube.provider, lambda: False
    request_path = request.node.callspec.params["youtube"]
    provider.search_youtube("-- --exec id; a 'film' \u00e9", now)
    links._youtube_search_command(provider.launcher, provider.tools["youtube"], "film", now, depth=9999)
    provider.youtube_duration("-Scfixture1", now)
    monkeypatch.setattr(torrent_bandwidth, "RELAUNCH_MIN_S", 0.0)
    job = youtube.stage / "job"
    job.mkdir()
    provider.playback_state = lambda: (
        {"throughput_bps": 1_000_000, "buffer_s": 1.0, "playback_bps": 900_000}
        if Path(NAME).with_suffix(".part").name in {path.name for path in job.iterdir()} else None)
    done = provider.acquire(links.parse_link("https://youtu.be/-Scfixture1"), job, lambda _stage: None,
                            lambda *_: None, now)
    assert done.read_bytes() == PAYLOAD
    calls = youtube.calls()
    assert [Path(call[0]).name for call in calls] == ["yt-dlp"] * 5 + ["ffprobe"]
    assert [word for word in ("--flat-playlist", "--limit-rate") for call in calls if word in call] == [
        "--flat-playlist", "--flat-playlist", "--limit-rate"]
    assert refused(calls) == []
    for call in calls[:5]:
        assert call[1:5] == ["--ignore-config", "--no-plugin-dirs", "--no-remote-components", "--no-js-runtimes"]
        assert ("quickjs:" + request_path in call) is bool(request_path)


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
    app.provider.tools["youtube"] = str(app.stage / "bin" / "yt-dlp")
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
                     "link_acquisition._youtube_search_command"}


ARIA2 = next(call for call in deb_link_worker.local_calls(PurePosixPath("/stage")) if call[0].endswith("aria2c"))
PROBE = next(call for call in deb_link_worker.local_calls(PurePosixPath("/stage")) if call[0].endswith("ffprobe"))
FETCH = next(call for call in link_namespace_check.real_calls(PurePosixPath("/stage")) if "--max-time" in call)
SEARCH, VIDEO, FILM = ([YTDLP, *(word if isinstance(word, str) else {
    "ytsearch": "ytsearch9:film", "https": "https://www.youtube.com/watch?v=scFixture01"}.get(word.pattern.split("[")[0].split(":")[0], "1000")
    for word in call)] for call in bwrap.YTDLP_CALLS[:3])
LIMITED = [*FILM[:5], "--limit-rate", "1000", *FILM[5:]]
YT_ORDERS = [  # each makes yt-dlp run a program, or read or write something the app did not ask for
    ["--exec", "id"], ["--exec=id"], ["--exec-before-download", "id"], ["--netrc-cmd", "id"], ["--netrc"],
    ["--downloader", "/stage/x"], ["--external-downloader=/stage/x"], ["--downloader-args", "x:y"],
    ["--ffmpeg-location", "/stage"], ["--use-postprocessor", "Exec"], ["--postprocessor-args", "x:y"],
    ["--js-runtimes", "node:/stage/node"], ["--js-runtimes", "quickjs:/stage/qjs"],
    ["--remote-components", "ejs:github"], ["--plugin-dirs", "/stage"], ["--config-locations", "/stage/c"],
    ["--alias", "x", "--exec id"], ["--preset-alias", "mp3"], ["--batch-file", "/stage/list"], ["-a", "/stage/list"],
    ["--load-info-json", "/stage/i"], ["--cookies", "/stage/c"], ["--cookies-from-browser", "firefox"],
    ["--enable-file-urls"], ["--paths", "/stage"], ["--print-to-file", "x", "/stage/y"], ["--proxy", "http://x"],
    ["--update"], ["--update-to", "x/y@z"], ["--cache-dir", "/stage"], ["--verbose"], ["--exe", "id"], ["-v"]]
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
    # yt-dlp: each of those orders first, in the middle, last, and after the options end.
    *([*call[:at], *words, *call[at:]] for call in (SEARCH, VIDEO, FILM, LIMITED) for words in YT_ORDERS
      for at in (1, 7, len(call) - 2, len(call) - 1, len(call))),
    # An off switch left out, shortened, repeated or moved.
    *([*call[:at], *call[at + 1:]] for call in (SEARCH, VIDEO, FILM) for at in range(1, len(call))),
    changed(FILM, "--ignore-config", "--ignore-conf"), changed(FILM, "--ignore-config", *["--ignore-config"] * 2),
    [FILM[0], FILM[2], FILM[1], *FILM[3:]],
    # Values in another form: a name that leaves the folder, other sites, a second line.
    *(changed(FILM, "%(title).100B.%(ext)s", name) for name in ("/stage/x", "../x", "%(title)s", "%(title).100B.%(ext)s\n")),
    *(changed(FILM, "!is_live", form) for form in ("is_live", "-")), changed(LIMITED, "1000", "1K"),
    *([*call[:-1], url] for call in (VIDEO, FILM) for url in (
        "https://example.org/x", "file:///etc/passwd", "http://www.youtube.com/watch?v=scFixture01", "--exec", "ytsearch9:film",
        "https://www.youtube.com/watch?v=scFixture01\n", "https://www.youtube.com/watch?v=scFixture01&list=x",
        "https://www.youtube.com/playlist?list=x")),
    *([*SEARCH[:-1], text] for text in ("film", "ytsearch:film", "ytsearchall:film", "ytsearch99999:film", "ytsearch9:",
                                        "ytsearch9:a\nb", "https://www.youtube.com/watch?v=scFixture01")),
    [YTDLP], [YTDLP, "--version", "--exec"], [YTDLP, "--versio"], [YTDLP, "-U"], ["/usr/lib/smoothcast/../smoothcast/yt-dlp", "--version"],
    ["/home/x/yt-dlp", *FILM[1:]], ["/usr/lib/smoothcast/SmoothCast", "--version"],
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


@pytest.mark.parametrize("call", [
    ["/usr/bin/curl", "--version"], ["/usr/bin/curl", "--config", "x"], ["/home/someone/bin/yt-dlp", "--anything"], []])
@pytest.mark.parametrize("failure", [OSError(24, "x"), PermissionError(), UnicodeDecodeError("ascii", b"x", 0, 1, "x")])
def test_user_0_is_refused_when_its_start_cannot_be_read(monkeypatch, capsys, tmp_path, failure, call):
    """Whatever the folder: the answer must not depend on where it was started (#10703)."""
    real = Path.read_text

    def read_text(path, *args, **kwargs):
        if str(path) == "/proc/self/uid_map":
            raise failure
        return real(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert bwrap.in_one_user_namespace() is False  # an ordinary account is never the helper's
    assert not bwrap.foreign_call(call or ["x"])
    for name in ("Popen", "run", "check_output"):
        monkeypatch.setattr(subprocess, name, lambda *a, **k: pytest.fail("a program was started"))
    monkeypatch.setattr(bwrap.link_egress, "EgressProxy", lambda *a: pytest.fail("the network was opened"))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert bwrap.main(list(call)) == 2
    assert capsys.readouterr().err == "link_sandbox_bwrap: refused: cannot tell how it was started\n"
    if call:
        assert peer.main(list(call)) == 2
        assert capsys.readouterr().err == "Peer isolation refused: cannot tell how it was started\n"
    with pytest.raises(bwrap.StartUnknown):
        bwrap.staging_folder(["--staging", str(tmp_path), *call], tmp_path)
    with pytest.raises(bwrap.StartUnknown):
        bwrap.foreign_call(call or ["x"])


@pytest.mark.parametrize("euid,nested", [(1000, False), (1000, True), (0, False)])
def test_an_installation_without_the_helper_may_still_run_anything(monkeypatch, euid, nested):
    monkeypatch.setattr(os, "geteuid", lambda: euid)
    monkeypatch.setattr(bwrap, "in_one_user_namespace", lambda: nested)
    assert not bwrap.foreign_call(["/home/someone/bin/yt-dlp", "--anything"])
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(bwrap, "in_one_user_namespace", lambda: True)
    assert bwrap.foreign_call(["/home/someone/bin/yt-dlp", "--anything"])


@pytest.mark.parametrize("selector", [links.YOUTUBE_FORMAT, links.YOUTUBE_READY])
@pytest.mark.parametrize("js", [[], ["--js-runtimes", "quickjs:/usr/bin/qjs"],
                                  ["--js-runtimes", "quickjs:/usr/lib/smoothcast/qjs"]])
@pytest.mark.parametrize("rate", [[], ["--limit-rate", "1000"]])
def test_only_fixed_youtube_format_choices_are_admitted(selector, js, rate):
    at = FILM.index("--format") + 1
    call = FILM[:at] + [selector] + FILM[at + 1:]
    call = call[:5] + js + rate + call[5:]
    assert bwrap.app_call(call)
    for wrong in ("best", "bestvideo+bestaudio", selector + "/best", selector + "\n",
                  "--exec=id", "best[height<=2160]"):
        changed_call = changed(call, selector, wrong)
        assert not bwrap.app_call(changed_call)
