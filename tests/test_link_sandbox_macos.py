"""The macOS package's launcher: what the app does with it, and what it will run (#10800).

The isolation itself is attacked on hosted Macs by scripts/ci/packaged_youtube_macos.py."""
from __future__ import annotations

import ast
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

import pytest

if os.name != "posix":
    pytest.skip("the launcher uses UNIX process limits", allow_module_level=True)
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "packaging")]

import frozen_runtime
import link_acquisition as links
import link_isolation_test
import link_provision
import link_sandbox_macos as launcher
import link_sandbox_probe as probe
import link_setup
import ytdlp_macos


@pytest.fixture
def package(monkeypatch, tmp_path):
    programs = (tmp_path / "SmoothCast ünï.app" / "Contents" / "MacOS").resolve()
    programs.mkdir(parents=True)
    for name in ("SmoothCast", "link-sandbox", "yt-dlp", "qjs", "ffmpeg", "ffprobe"):
        (programs / name).write_bytes(b"\xcf\xfa\xed\xfe" + name.encode())
        (programs / name).chmod(0o755)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(programs / "SmoothCast"))
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(links.shutil, "which", lambda name, **_: None)  # as on a new Mac
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "receipt.json")
    return programs


def test_a_plain_install_has_everything_and_only_youtube(package):
    provider = links.CommandProvider(("youtube", "magnet"))
    assert provider.launcher == str(package / "link-sandbox") == link_provision.default_launcher()
    assert provider.tools["youtube"] == str(package / "yt-dlp") and provider.probe == str(package / "ffprobe")
    assert links._js_runtime(provider.tools["youtube"]) == ["--js-runtimes", f"quickjs:{package / 'qjs'}"]
    assert link_provision.unsupported_platform() == "" == link_provision.unsupported_reason()
    assert link_provision.magnets_unsupported() == "macOS"
    assert "not available in SmoothCast for macOS" in link_provision.unsupported_reason(peer=True)
    assert link_provision.install(peer=True)[0] is False
    assert frozen_runtime.keep_inherited_access(package / "qjs")  # only Windows has anything to do there


def test_a_package_without_its_launcher_offers_nothing(package):
    (package / "link-sandbox").unlink()
    assert link_provision.unsupported_platform() == "macOS" == link_provision.magnets_unsupported()
    assert links.CommandProvider(("youtube",)).launcher == "" and not link_provision.install()[0]


def test_youtube_stays_off_when_the_isolation_cannot_be_shown(package, monkeypatch):
    """A Mac without sandbox-exec, and one where the attack test finds a way out."""
    provider = links.CommandProvider(("youtube",))
    answers = [subprocess.CompletedProcess([], 2, b"", b"link-sandbox: this version of macOS has no sandbox"),
               subprocess.CompletedProcess([], 0, b"", b"")]
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: answers.pop(0))
    ready, why = link_setup.prepare_room(provider)
    assert not ready and "no sandbox" in why
    monkeypatch.setattr(probe, "qualify", lambda path, python: probe.Qualification(
        False, {**dict.fromkeys(probe.CHECKS, "pass"), "home_denied": "FAIL"}, "NOT isolated: home_denied"))
    ready, why = link_setup.prepare_room(provider)
    assert not ready and "home_denied" in why
    assert provider.capabilities()["youtube"] is False and not provider.search_available()


def test_the_launcher_runs_only_the_packages_own_tools(package, tmp_path):
    other = tmp_path / "yt-dlp"
    other.write_bytes(b"x")
    for name in launcher.TOOLS:
        assert launcher.inside_command([str(package / name), "-version"], package) == [str(package / name), "-version"]
    for bad in (str(other), "yt-dlp", *(str(package / name) for name in ("SmoothCast", "qjs", "ffmpeg", "link-sandbox", "none"))):
        with pytest.raises(launcher.Refused):
            launcher.inside_command([bad], package)
    assert launcher.inside_command(["isolation-test", "{}"], package)[1:] == ["--confined-test", "{}"]
    with pytest.raises(ValueError):
        launcher.inside_command(["isolation-test", "import os"], package)


def test_a_staging_folder_that_holds_more_is_refused(package, tmp_path, monkeypatch):
    home = tmp_path / "home"
    staging = home / "Library" / "job"
    staging.mkdir(parents=True)
    monkeypatch.chdir(staging)
    app = package.parent
    assert launcher.staging_folder(home.resolve(), app) == staging.resolve()
    for folder in (home, tmp_path, app, package, Path("/")):
        monkeypatch.chdir(folder)
        with pytest.raises(launcher.Refused):
            launcher.staging_folder(home.resolve(), app)


def test_the_rules_name_one_program_one_folder_and_at_most_one_socket():
    app, staging, egress = Path("/Applications/S \"c\\.app/Contents"), Path("/Users/a/job"), Path("/private/tmp/sc/e")
    worker = launcher.profile(app / "MacOS/yt-dlp", staging, app, egress)
    helper = launcher.profile(app / "MacOS/qjs", staging, app)
    for rules in (worker, helper):
        assert rules.startswith("(version 1)\n(deny default)\n") and "process-fork" not in rules
        assert rules.count("process-exec") == 1 and rules.count("(allow file-read* file-write* ") == 1
        assert '(allow file-read* file-write* (subpath "/Users/a/job"))' in rules
        assert "mach" not in rules and "{" not in rules
        assert rules.index("(allow file-read* file-write* ") < rules.index(
            '(deny file-write-create file-write-unlink (literal "/Users/a/job"))')  # the folder itself, not what is in it
        denied = rules[rules.index("(deny file-write-acl"):]  # after the staging folder's rule: the last one counts
        assert rules.index("(allow file-read* file-write* ") < rules.index("(deny file-write-acl")
        assert "file-write-flags" in denied and "(deny file-link)" in denied and "kern.hostname" not in rules
    assert worker.count("network") == 1 and '(allow network-outbound (literal "/private/tmp/sc/e"))' in worker
    assert "network" not in helper and '(subpath "/Applications' not in helper
    assert r'(subpath "/Applications/S \"c\\.app/Contents")' in worker
    with pytest.raises(launcher.Refused):
        launcher.quoted("/Users/a\n(allow default)")


def test_nothing_of_the_users_environment_reaches_a_tool(monkeypatch):
    monkeypatch.setenv("SC_SECRET", "x")
    environment = launcher.tool_environment(Path("/Users/a/job"))
    assert "SC_SECRET" not in environment and environment["HTTPS_PROXY"] == launcher.PROXY
    assert environment["HOME"] == environment["TMPDIR"] == "/Users/a/job/" + launcher.TEMPORARY


# ------------------------------------------------------------------------ the list of helper calls
STAGE = Path("/Users/a/job")


def _calls_of_ytdlp(tmp_path, monkeypatch) -> list[list[str]]:
    """What the pinned yt-dlp really asks for, in every case the app's options and YouTube can lead to."""
    pytest.importorskip("yt_dlp")  # part of the package, not of the development tools
    from yt_dlp.postprocessor import ffmpeg
    asked: list[list[str]] = []

    class Popen:
        @staticmethod
        def run(command, **_kwargs):
            asked.append([str(word) for word in command])
            kind = {"-print_format": '{"format": {"format_name": "mpegts"}, "streams": []}'}
            shown = next((text for word, text in kind.items() if word in command), "codec_name=aac\ncodec_type=audio\n")
            if command[-1].startswith("file:") and command[0].endswith("ffmpeg"):
                Path(command[-1].removeprefix("file:")).write_bytes(b"x")
            return shown, "", 0
    banner = "ffmpeg version 9.1\n  libavformat    62.  3.100 / 62.  3.100\nsetts\n"

    def version(path, words, **_kwargs):
        asked.append([str(path), *words])
        return banner.replace("ffmpeg", Path(path).name, 1)
    monkeypatch.setattr(ffmpeg, "Popen", Popen)
    monkeypatch.setattr(ffmpeg, "_get_exe_version_output", version)
    monkeypatch.setattr(ffmpeg.FFmpegPostProcessor, "_version_cache", {None: None})
    monkeypatch.chdir(tmp_path)

    def name(text: str) -> str:
        Path(text).write_bytes(b"x")
        return text

    def merge(ext: str, protocol: str = "https") -> None:
        parts = [name(f"A_film-100%_a+b.f{n}.{ext}") for n in (1, 2)]
        ffmpeg.FFmpegMergerPP(None).run({
            "filepath": f"A_film-100%_a+b.{ext}", "vcodec": "avc1", "ext": ext, "__files_to_merge": parts, "requested_formats": [
                {"vcodec": "avc1", "acodec": "none", "protocol": protocol, "filepath": parts[0]},
                {"vcodec": "none", "acodec": "aac", "protocol": protocol, "filepath": parts[1]}]})
    for ext in ("mp4", "webm", "mkv"):
        merge(ext)
    merge("mp4", "m3u8_native")
    one = {"filepath": name("Film.mp4"), "ext": "mp4", "protocol": "m3u8_native", "vcodec": "avc1", "acodec": "aac"}
    ffmpeg.FFmpegFixupM3u8PP(None).run(dict(one))
    ffmpeg.FFmpegFixupStretchedPP(None).run({**one, "stretched_ratio": 16 / 9})
    ffmpeg.FFmpegFixupDuplicateMoovPP(None).run(dict(one))
    ffmpeg.FFmpegFixupM4aPP(None).run({"filepath": name("Sound.m4a"), "ext": "m4a", "container": "m4a_dash",
                                       "vcodec": "none", "acodec": "aac"})
    return asked


def test_every_helper_call_of_the_pinned_ytdlp_is_allowed(tmp_path, monkeypatch):
    asked = _calls_of_ytdlp(tmp_path, monkeypatch)
    assert {Path(words[0]).name for words in asked} == {"ffmpeg", "ffprobe"} and len(asked) >= 11
    refused = [words for words in asked if launcher.helper_call(words, STAGE) is None]
    assert refused == []
    # and no call is on the list that nothing was seen to make
    for name in ("ffmpeg", "ffprobe"):
        seen = {next(n for n, call in enumerate(launcher.HELPER_CALLS[name]) if len(call) == len(words) - 1 and all(
            not isinstance(wanted, str) or wanted == word for word, wanted in zip(words[1:], call)))
            for words in asked if Path(words[0]).name == name}
        assert seen == set(range(len(launcher.HELPER_CALLS[name])))


def test_quickjs_gets_only_ytdlps_own_script(tmp_path, monkeypatch):
    pytest.importorskip("yt_dlp")
    from yt_dlp.extractor.youtube.jsc._builtin import quickjs
    (tmp_path / launcher.TEMPORARY).mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / launcher.TEMPORARY))
    asked = []

    class Popen:
        returncode = 0

        def __init__(self, command, **_kwargs):
            asked.append([command, Path(command[-1]).read_text(encoding="utf-8")])

        def __enter__(self):
            return self

        def __exit__(self, *_why):
            return None

        def communicate_or_kill(self):
            return "solved", ""
    monkeypatch.setattr(quickjs, "Popen", Popen)
    provider = SimpleNamespace(
        _QJS_MIN_RECOMMENDED=quickjs.QuickJSJCP._QJS_MIN_RECOMMENDED, logger=SimpleNamespace(debug=lambda _text: None),
        runtime_info=SimpleNamespace(name="quickjs", path="/x/qjs", version_tuple=(2026, 6, 4)))
    assert quickjs.QuickJSJCP._run_js_runtime(provider, "the challenge") == "solved"
    [[command, text]] = asked
    assert text == "the challenge" and launcher.helper_call(command, tmp_path) == ("qjs", command[1:])
    script = f"{STAGE}/{launcher.TEMPORARY}/tmpab_1.js"
    assert launcher.helper_call(["/x/qjs", "--script", script], STAGE) == ("qjs", ["--script", script])
    assert launcher.helper_call(["/x/qjs", "--help"], STAGE)


@pytest.mark.parametrize("words", [
    [], "qjs", ["qjs"], ["/bin/sh", "-c", "x"], ["qjs", "--std", "--script", f"{STAGE}/{launcher.TEMPORARY}/a.js"],
    ["qjs", "--script", "/Users/a/.zshrc"], ["qjs", "--script", f"{STAGE}/{launcher.TEMPORARY}/../../b.js"],
    ["qjs", "--script", f"{STAGE}/a.js"], ["ffmpeg", "-version", "x"], ["ffprobe", "-show_streams", "file:/etc/hosts"],
    ["ffprobe", "-show_streams", "http://127.0.0.1/a.mp4"], ["ffprobe", "-show_streams", "file:-a.mp4"],
    ["ffprobe", "-show_streams", "file:a.m3u8"], ["ffprobe", "-show_streams", "file:a.mp4\n"], ["ffprobe", "-show_streams", 5],
    ["ffmpeg", *launcher._RUN, "-i", "file:a.mp4", "-i", "concat:a.mp4", "-c", "copy", "-map", "0:v:0", "-map", "1:a:0",
     "-movflags", "+faststart", "file:b.mp4"],
])
def test_any_other_helper_call_is_refused(words):
    assert launcher.helper_call(words, STAGE) is None


# --------------------------------------------------------------------------- a start after another
@pytest.fixture
def supervisor(monkeypatch, tmp_path):
    for name in ("program_folder", "app_folder"):
        monkeypatch.setattr(launcher, name, lambda: tmp_path)
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **_where: str(tmp_path / "private"))

    def ended(code: int) -> None:
        raise SystemExit(code)
    monkeypatch.setattr(os, "_exit", ended)
    return lambda: launcher.Supervisor(1, 1, tmp_path, ["yt-dlp"])


def test_a_restarted_download_keeps_its_temporary_folder(supervisor, tmp_path):
    first, second, third = supervisor(), supervisor(), supervisor()
    first.take_temporary()
    (tmp_path / launcher.TEMPORARY / "old").touch()
    ending = threading.Timer(0.3, lambda: pytest.raises(SystemExit, first.finish, 0))
    ending.start()
    second.take_temporary(patience=20)
    ending.join()
    assert list((tmp_path / launcher.TEMPORARY).iterdir()) == []
    with pytest.raises(SystemExit):
        third.finish(0)  # refused before it had a folder: it leaves the other's alone
    assert (tmp_path / launcher.TEMPORARY).is_dir()


def test_a_temporary_folder_that_nobody_will_remove_does_not_block_the_next_start(supervisor, tmp_path):
    supervisor().take_temporary()
    (tmp_path / launcher.TEMPORARY / "old").touch()
    supervisor().take_temporary(patience=0)
    assert list((tmp_path / launcher.TEMPORARY).iterdir()) == []


def test_a_start_whose_own_launcher_has_ended_leaves_the_folder_to_the_next(supervisor, tmp_path):
    """It waits for an earlier one; meanwhile its job is restarted again, and that start has the folder now."""
    old, new = supervisor(), supervisor()
    new.take_temporary()
    (tmp_path / launcher.TEMPORARY / "new").touch()
    looks = iter([False, False, True])
    with pytest.raises(SystemExit) as end:
        old.take_temporary(patience=20, ended=lambda: next(looks))
    assert end.value.code == launcher.REFUSED
    with pytest.raises(SystemExit):
        old.take_temporary(patience=0, ended=lambda: True)  # also when its patience is over at the same moment
    assert (tmp_path / launcher.TEMPORARY / "new").exists()


@pytest.mark.parametrize(("code", "said", "fine"), [(1, "{address}: Operation not permitted", True), (0, "{address}: ", False),
                                                     (1, "sandbox-exec: bad rules", False)])
def test_the_self_test_tries_the_network_under_a_helpers_rules(supervisor, monkeypatch, code, said, fine):
    started = []

    def start(self, command, egress, **_more):
        started.append((command, egress))
        text = said.format(address=command[-1]).encode()
        child = SimpleNamespace(returncode=code, poll=lambda: code, stderr=io.BytesIO(text))
        self.children.append(child)
        return child
    monkeypatch.setattr(launcher.Supervisor, "start", start)
    one = supervisor()
    spec = {"loopback": 11, "loopback6": 12, "lan": 13, "lan_ip": "192.168.0.9"}
    if not fine:
        with pytest.raises(launcher.Refused):
            one.test_a_helper(spec)
        return
    one.test_a_helper(spec)
    assert [command[-1] for command, _ in started] == ["tcp://127.0.0.1:11", "tcp://[::1]:12", "tcp://192.168.0.9:13"]
    assert all(Path(command[0]).name == "ffprobe" and egress is None for command, egress in started) and one.children == []
    started.clear()
    one.test_a_helper({"loopback": 11, "loopback6": 0, "lan": 0, "lan_ip": None})
    assert len(started) == 1


def test_the_self_test_stops_when_its_own_launcher_has_ended(supervisor, monkeypatch):
    def start(self, _command, _egress, **_more):
        child = SimpleNamespace(returncode=None, poll=lambda: None, kill=lambda: None, stderr=io.BytesIO())
        self.children.append(child)
        return child
    monkeypatch.setattr(launcher.Supervisor, "start", start)
    looks = iter([False, True])
    with pytest.raises(SystemExit) as end:
        supervisor().test_a_helper({"loopback": 11}, lambda: next(looks))
    assert end.value.code == launcher.REFUSED


def test_no_program_starts_once_the_folders_name_leads_elsewhere(supervisor, monkeypatch, tmp_path):
    job, other = tmp_path / "job", tmp_path / "other"
    job.mkdir()
    other.mkdir()
    monkeypatch.chdir(job)
    started = []
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda command, **_more: started.append(command))
    one = supervisor()
    one.staging = job
    one.start(["/x/qjs"], None)
    job.rename(tmp_path / "away")
    job.symlink_to(other)
    with pytest.raises(launcher.Refused):
        one.start(["/x/qjs"], None)
    assert len(started) == 1


# ------------------------------------------------------------------------------ the saved result
def test_a_result_is_for_one_build_of_macos(package, monkeypatch):
    path = str(package / "link-sandbox")
    good = probe.Qualification(True, dict.fromkeys(probe.CHECKS, "pass"), "isolation verified")
    monkeypatch.setattr(probe, "_system", lambda: "25A100")
    assert probe.save(path, good) and probe.is_verified(path)
    assert json.loads(probe.cache_path().read_text(encoding="utf-8"))["system"] == "25A100"
    monkeypatch.setattr(probe, "_system", lambda: "25B200")
    assert not probe.is_verified(path)  # macOS was updated
    monkeypatch.setattr(probe, "_system", lambda: "")
    assert not probe.is_verified(path) and not probe.save(path, good)  # a build that cannot be read


def test_an_earlier_result_without_a_build_runs_the_test_again(package, monkeypatch):
    path = str(package / "link-sandbox")
    good = probe.Qualification(True, dict.fromkeys(probe.CHECKS, "pass"), "isolation verified")
    monkeypatch.setattr(probe, "_system", lambda: None)  # as written before, and on other systems
    assert probe.save(path, good) and probe.is_verified(path)
    assert "system" not in json.loads(probe.cache_path().read_text(encoding="utf-8"))
    monkeypatch.setattr(probe, "_system", lambda: "25A100")
    assert not probe.is_verified(path)


@pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")
def test_the_build_is_read_from_the_system():
    told = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.osversion"], capture_output=True, text=True, check=True).stdout.strip()
    assert probe._system() == told != ""


def test_a_jobs_folder_is_removed_even_if_a_tool_has_only_just_ended(monkeypatch, tmp_path):
    folder, real, calls = tmp_path / "job", links.shutil.rmtree, []
    folder.mkdir()

    def rmtree(path, **more):
        calls.append(path)
        if len(calls) > 2:  # before that, a last file arrives each time
            real(path, **more)
    monkeypatch.setattr(links.shutil, "rmtree", rmtree)
    monkeypatch.setattr(links.time, "sleep", lambda _seconds: None)
    links._remove_staging(folder)
    assert not folder.exists() and len(calls) == 3


# ---------------------------------------------------------------------------- yt-dlp's side of it
def test_ytdlp_gets_answers_from_the_supervisor_and_addresses_only_for_the_proxy(monkeypatch):
    ours, theirs = socket.socketpair()
    plain = ytdlp_macos._system_socket
    for place, name in ((socket, "socket"), (socket, "getaddrinfo"), (subprocess, "Popen")):
        monkeypatch.setattr(place, name, getattr(place, name))  # put back afterwards
    monkeypatch.setenv("SC_LINK_CHANNEL", str(theirs.detach()))
    monkeypatch.setenv("SC_LINK_EGRESS", "/private/tmp/sc/e")
    replies = [{"code": 0, "out": "é ok", "err": ""}, {"refused": "not a call SmoothCast makes"}]
    asked = []

    def supervise() -> None:
        for reply in replies:
            size, = struct.unpack(">I", launcher.received(ours, 4))
            asked.append(json.loads(launcher.received(ours, size)))
            body = json.dumps(reply).encode()
            ours.sendall(struct.pack(">I", len(body)) + body)
    threading.Thread(target=supervise, daemon=True).start()
    ytdlp_macos.install_if_confined()
    assert "SC_LINK_CHANNEL" not in os.environ
    with subprocess.Popen(["qjs", "--help"], stdin=-1, stdout=-1, stderr=-1, text=True) as process:
        assert process.communicate() == ("é ok", "") and process.returncode == 0
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(["uname", "-p"])
    assert asked == [["qjs", "--help"], ["uname", "-p"]]
    assert socket.getaddrinfo("proxy.invalid", 3128)[0][4] == "/private/tmp/sc/e"
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("www.youtube.com", 443)
    with socket.socket(socket.AF_UNIX) as end:
        end.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    assert issubclass(socket.socket, plain)
    ours.close()


def test_ytdlp_works_as_before_when_nothing_confines_it(monkeypatch):
    monkeypatch.delenv("SC_LINK_CHANNEL", raising=False)
    before = socket.socket, socket.getaddrinfo, subprocess.Popen
    ytdlp_macos.install_if_confined()
    assert before == (socket.socket, socket.getaddrinfo, subprocess.Popen)


def test_the_fixed_test_leaves_itself_running_where_it_can_have_no_child(monkeypatch, capsys, tmp_path):
    left = []
    monkeypatch.setattr(link_isolation_test, "reach", lambda *_a: False)
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("a confined program has no child"))
    link_isolation_test.isolation({"loopback": 1, "metadata": "169.254.169.254", "canary": str(tmp_path / "none"),
                                   "tag": "smoothcast-qualify-0123456789ab"}, hold=lambda: left.append(1))
    assert left == [1] and json.loads(capsys.readouterr().out.removeprefix("QUALIFY "))["child"] is True


def test_what_a_launcher_left_behind_is_found_on_a_mac(monkeypatch):
    import psutil

    class Process:
        def __init__(self, pid, words, status="running", silent=False):
            self.pid, self.words, self.state, self.silent = pid, words, status, silent

        def status(self):
            return self.state

        def cmdline(self):
            if self.silent:
                raise psutil.AccessDenied(self.pid)
            return self.words

        def name(self):
            return self.words[0]

        def uids(self):
            return type("Ids", (), {"real": 501})
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(psutil, "Process", lambda: Process(-1, ["pytest"]))
    monkeypatch.setattr(psutil, "process_iter", lambda: iter([
        Process(-2, ["link-sandbox", "--confined-test", "tag-1"]), Process(-3, ["link-sandbox", "tag-1"], psutil.STATUS_ZOMBIE),
        Process(-4, ["other"], silent=True), Process(-5, ["link-sandbox"], silent=True), Process(-6, ["other", "tag-2"])]))
    assert probe._tagged("tag-1") == [-2, -5]


def test_the_mac_package_carries_the_worker_its_helpers_and_their_licences():
    text = (ROOT / "packaging" / "SmoothCast.spec").read_text(encoding="utf-8")
    block = next(node for node in ast.parse(text).body if isinstance(node, ast.If)
                 and ast.unparse(node.test) == "sys.platform in {'win32', 'darwin'}" and "qjs" in ast.unparse(node))
    source = ast.unparse(block)
    assert "('qjs', 'macos')" in source and "name='link-sandbox'" in source and "QuickJS-LICENSE.txt" in source


@pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")
def test_resident_memory_is_read_from_the_system():
    assert 1 << 20 < launcher.memory_used(os.getpid()) < 8 << 30
