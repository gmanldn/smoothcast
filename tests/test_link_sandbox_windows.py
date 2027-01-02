"""The Windows package's launcher: what the app does with it, and what it will run (#10727).

The isolation itself is attacked on hosted Windows by scripts/ci/windows_link_check.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import frozen_runtime
import link_acquisition as links
import link_diagnostics
import link_egress
import link_provision
import link_sandbox_probe as probe
import link_sandbox_windows as launcher
import link_setup


@pytest.fixture
def package(monkeypatch, tmp_path):
    app = tmp_path / "app"
    (app / "ffmpeg").mkdir(parents=True)
    for name in ("SmoothCast.exe", "link-sandbox.exe", "yt-dlp.exe", "qjs.exe", "ffmpeg/ffprobe.exe"):
        (app / name).write_bytes(b"MZ " + name.encode())
        (app / name).chmod(0o755)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "SmoothCast.exe"))
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(links.shutil, "which", lambda name, **_: None)  # as on a new computer
    monkeypatch.setattr(links.media_tools, "find_media_tool", lambda name: str(app / "ffmpeg" / f"{name}.exe"))
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "receipt.json")
    return app


def test_a_plain_install_has_everything_and_only_youtube(package):
    provider = links.CommandProvider(("youtube", "magnet"))
    assert provider.launcher == str(package / "link-sandbox.exe") == link_provision.default_launcher()
    assert provider.tools["youtube"] == str(package / "yt-dlp.exe") == frozen_runtime.bundled_program("yt-dlp")
    assert links._js_runtime(provider.tools["youtube"]) == ["--js-runtimes", f"quickjs:{package / 'qjs.exe'}"]
    assert links._js_runtime("/elsewhere/yt-dlp.exe") == []
    assert links._youtube_start(provider.tools["youtube"])[:4] == [
        "--ignore-config", "--no-plugin-dirs", "--no-remote-components", "--no-js-runtimes"]
    assert link_provision.unsupported_platform() == "" == link_provision.unsupported_reason()
    assert link_provision.magnets_unsupported() == "Windows"
    assert "not available in SmoothCast for Windows" in link_provision.unsupported_reason(peer=True)
    assert link_provision.install(peer=True)[0] is False
    assert link_diagnostics.download_tools_notice() == ""  # no apt command on Windows


def test_a_package_without_its_launcher_offers_nothing(package):
    (package / "link-sandbox.exe").unlink()
    assert link_provision.unsupported_platform() == "Windows" == link_provision.magnets_unsupported()
    assert links.CommandProvider(("youtube",)).launcher == ""
    assert not link_provision.install()[0]


def test_setup_prepares_then_qualifies_without_curl(package, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command[1:])
        return subprocess.CompletedProcess(command, 0, b"", b"")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(probe, "qualify", lambda path, python: probe.Qualification(
        True, {name: "pass" for name in probe.CHECKS}, "isolation verified"))
    provider = links.CommandProvider(("youtube", "magnet"))
    provider.search_curl = "C:/Windows/System32/curl.exe"
    assert link_setup.prepare_room(provider) == (True, "Qualified search tools: ffprobe, yt-dlp.")
    assert calls == [["--prepare"], [str(package / "yt-dlp.exe"), "--version"],
                     [str(package / "ffmpeg/ffprobe.exe"), "-version"]]
    assert provider.capabilities() == {"youtube": True, "magnet": False}
    assert provider.search_available() and not provider.magnet_search_available()


def test_a_failed_preparation_is_reported(package, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda command, **k: subprocess.CompletedProcess(command, 2, b"", b"no access"))
    assert link_provision.install() == (False, "could not prepare the launcher: no access")


def test_the_launcher_runs_only_the_packages_own_tools(package, tmp_path):
    other = tmp_path / "other.exe"
    other.write_bytes(b"MZ")
    for name in ("yt-dlp.exe", "ffmpeg/ffprobe.exe"):
        tool = str(package / name)
        assert launcher.inside_command([tool, "-version"], package) == ["--run", tool, "-version"]
    for bad in (str(other), "yt-dlp.exe", str(package / "SmoothCast.exe"), str(package / "qjs.exe"),
                str(package / "link-sandbox.exe"), str(package / "missing.exe")):
        with pytest.raises(launcher.Refused):
            launcher.inside_command([bad], package)
    assert launcher.inside_command(["isolation-test", "{}"], package) == ["--isolation-test", "{}"]
    with pytest.raises(ValueError):
        launcher.inside_command(["isolation-test", "import os"], package)


def test_a_staging_folder_that_holds_more_is_refused(package, tmp_path, monkeypatch):
    home, system = tmp_path / "home", tmp_path / "windows"
    staging = home / "AppData" / "job"
    for folder in (staging, system):
        folder.mkdir(parents=True)
    monkeypatch.setenv("SystemRoot", str(system))
    monkeypatch.chdir(staging)
    assert launcher.staging_folder(home, package) == staging.resolve()
    for folder in (home, tmp_path, package, package / "ffmpeg", system, Path(staging.anchor)):
        monkeypatch.chdir(folder)
        with pytest.raises(launcher.Refused):
            launcher.staging_folder(home, package)


def test_the_tool_sees_nothing_of_the_users_environment(package, tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", "C:/Windows")
    monkeypatch.setenv("SC_PRIVATE", "private")
    names = launcher.tool_environment(package, tmp_path, "http://127.0.0.1:9")
    assert "SC_PRIVATE" not in names and names["HTTPS_PROXY"] == names["ALL_PROXY"] == "http://127.0.0.1:9"
    temporary = str(tmp_path / launcher.TEMPORARY)
    assert {names[name] for name in ("TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")} == {temporary}
    assert names["NO_PROXY"] == ""


def test_the_one_way_out_keeps_the_one_policy(tmp_path):
    """Connections that the launcher brings meet the same checks as those of the UNIX socket."""
    row = lambda address: (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))  # noqa: E731
    answers = {"mixed.test": [row("93.184.216.34"), row("127.0.0.1")], "private.test": [row("192.168.1.2")],
               "open.test": [row("93.184.216.34")]}
    reached = []

    def connect(family, address, port):
        reached.append(address)
        raise OSError("a fixture")
    proxy = link_egress.EgressProxy(None, resolver=lambda host, port, **_: answers[host], connector=connect)
    try:
        for host, answer in (("mixed.test:443", b"403"), ("private.test:443", b"403"), ("open.test:22", b"403"), ("open.test:443", b"502")):
            near, far = socket.socketpair()
            threading.Thread(target=proxy.serve, args=(far,), daemon=True).start()
            with near:
                near.settimeout(5)
                near.sendall(f"CONNECT {host} HTTP/1.1\r\n\r\n".encode())
                assert near.recv(64).split()[1] == answer, host
        assert reached == ["93.184.216.34"]
    finally:
        proxy.close()


@pytest.mark.skipif(os.name == "nt", reason="uses a shell-script launcher")
def test_a_tool_that_fills_the_disk_is_stopped(monkeypatch, tmp_path):
    """Regular looks at the staging folder and the free space are the disk limit on every system."""
    passes = tmp_path / "passes"
    passes.write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
    passes.chmod(0o755)
    staging = tmp_path / "job"
    staging.mkdir()
    monkeypatch.setattr(links, "MAX_BYTES", 8 << 20)
    provider = links.CommandProvider(("youtube",), launcher=str(passes))
    # Bounded, so a broken limit cannot fill the machine that runs this.
    code = "import os, time\nopen('pid', 'w').write(str(os.getpid()))\nwith open('fill', 'wb', 0) as f:\n  for _ in range(300): f.write(bytes(1 << 20)); time.sleep(0.01)"
    with pytest.raises(links.LinkError) as stopped:
        provider._run(sys.executable, ["-c", code], staging, lambda: False, lambda *_: None, time.monotonic() + 30)
    assert stopped.value.status == 507
    assert 8 << 20 < (staging / "fill").stat().st_size < 300 << 20
    with pytest.raises(ProcessLookupError):  # it ended with the refusal, not at its own last write
        os.kill(int((staging / "pid").read_text()), 0)


def test_windows_keeps_more_free_than_a_fast_tool_wrote_between_two_looks():
    measured = 1_056_964_608  # the largest on hosted Windows, with 0.25 s between two looks
    stop, start, seconds = links.WINDOWS_SPACE
    assert stop >= 1.5 * measured and seconds <= 0.05
    assert start - stop == links.SPACE[1] - links.SPACE[0]  # as much room as elsewhere to finish in
    assert links.SPACE == (512 * 1024**2, 2 * 1024**3, 0.25)
    assert (links.FREE_RESERVE, links.START_RESERVE, links.LOOK_SECONDS) == (links.WINDOWS_SPACE if sys.platform in ("win32", "darwin") else links.SPACE)


def test_only_this_sign_in_may_read_the_apps_folder():
    worker, now, before = "S-1-15-3-1024-7", "S-1-5-5-0-22", "S-1-5-5-0-11"
    user = "D:AI(A;OICIID;FA;;;SY)(A;OICIID;FA;;;S-1-5-21-1-2-3-1001)"
    grant = ["/grant", f"*{worker}:(OI)(CI)RX", f"*{now}:(OI)(CI)RX"]
    assert launcher.access_change(user, worker, now) == grant
    ours = f"(A;OICI;0x1200a9;;;{worker})"
    assert launcher.access_change(f"{user}{ours}(A;OICI;0x1200a9;;;{now})", worker, now) == []
    assert launcher.access_change(f"{user}{ours}(A;OICI;0x1200a9;;;{before})", worker, now) == ["/remove:g", f"*{before}", *grant]
    # Inherited from the folder above, it is not this folder's own and icacls could not remove it.
    assert launcher.access_change(f"{user}(A;OICIID;0x1200a9;;;{before})", worker, now) == grant


def test_a_finished_download_is_left_to_the_user_alone():
    mine, other, ended, sign_in = "S-1-15-2-1", "S-1-15-2-2", "S-1-15-2-3", "S-1-5-5-0-22"

    def rows(*names):
        return "D:AI(A;OICIID;FA;;;S-1-5-21-1-2-3-1001)" + "".join(f"(A;OICI;0x1301bf;;;{name})" for name in names)
    assert launcher.finished_names(rows(mine, sign_in), mine, {mine}) == [mine, sign_in]
    # Another run still works in the same folder, so the sign-in keeps its access until that one ends.
    assert launcher.finished_names(rows(mine, other, sign_in), mine, {mine, other}) == [mine]
    # One that was cancelled could not tidy up after itself.
    assert launcher.finished_names(rows(mine, ended, sign_in), mine, {mine}) == [mine, ended, sign_in]
    assert launcher.finished_names(rows(), mine, {mine}) == []


def test_the_kept_file_has_only_its_folders_permissions(package, tmp_path, monkeypatch):
    staging, calls, code = tmp_path / "job", [], [0]
    staging.mkdir()

    def run(command, **_kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, code[0], b"", b"")
    monkeypatch.setattr(subprocess, "run", run)
    provider = links.CommandProvider(("youtube",))
    provider.capabilities = lambda: {"youtube": True}
    provider._verify_media = lambda *_a, **_k: None
    provider._run = lambda tool, args, directory, *_a, **_k: (directory / "film.mp4").write_bytes(b"film")
    source = links.parse_link("https://www.youtube.com/watch?v=scFixture01")

    def acquire():
        return provider.acquire(source, staging, lambda *_: None, lambda *_: None, lambda: False)
    film = acquire()
    # That one file: nothing below a folder, and no link is followed.
    assert [command[1:] for command in calls] == [[str(film), "/reset", "/L", "/Q"]] and calls[0][0].endswith("icacls.exe")
    code[0] = 5
    with pytest.raises(links.LinkError, match="could not be made private"):
        acquire()
    (package / "link-sandbox.exe").unlink()  # elsewhere the worker makes files with the user's own permissions
    calls.clear()
    assert frozen_runtime.keep_inherited_access(film) and calls == []


def test_the_windows_qualification_uses_the_launchers_own_test(package):
    program = str(package / "link-sandbox.exe")
    assert probe._test_command(program, program, {"test": "isolation"}) == [program, "isolation-test", json.dumps({"test": "isolation"})]
