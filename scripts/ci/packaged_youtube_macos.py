#!/usr/bin/env python3
"""YouTube search and a pasted link in the packaged macOS app, with nothing set up (#10800).

    packaged_youtube_macos.py --app SmoothCast.app --report OUT.json

Runs only on a disposable hosted Mac, as its ordinary user with passwordless sudo. Like
``packaged_youtube.py`` it does what a new user does: open the app, search in Find, paste a link.
Then it replaces yt-dlp with ``hostile_macos_tool.c`` and attacks from inside the sandbox, through
the packaged launcher and supervisor. Every attack also runs without the sandbox, where it must
succeed: otherwise it proves nothing.

YouTube is replaced by ``fixture_youtube.py`` on this machine. Its address is from the AS112 sink
range, so the egress policy stays as shipped. The names lead to it through /etc/hosts and its
throwaway certificate is added to the app's list; both are put back. Nothing starts unless every
name leads there, so YouTube is never contacted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts"), str(ROOT / "src")]
import fixture_youtube as fixture
import headless_e2e as e2e
import link_sandbox_macos as launcher
import packaged_youtube
from packaged_youtube import need, wait

ADDRESS = packaged_youtube.ADDRESS
HOSTS = Path("/etc/hosts")
PATH = "/usr/bin:/bin:/usr/sbin:/sbin"  # what Finder gives an app: no Homebrew
OURS = ("yt-dlp", "qjs", "ffmpeg", "ffprobe", "link-sandbox")
STEPS = ("plain_install_brings_everything", "ready_without_setup", "search_finds_the_film", "cancel_ends_everything",
         "pasted_link_reaches_up_next", "magnets_are_not_offered", "a_killed_app_leaves_nothing",
         "hostile_tool_stays_confined", "hostile_tool_ends_with_its_job")


def run(*words, **more) -> str:
    done = subprocess.run([str(word) for word in words], capture_output=True, text=True, errors="replace",
                          timeout=more.pop("timeout", 90), check=False, **more)
    need(done.returncode == 0, f"{' '.join(map(str, words[:4]))}: {(done.stderr or done.stdout)[-600:]}")
    return done.stdout


def running(text: str) -> list[int]:
    """This check's own processes whose command line has *text*."""
    rows = subprocess.run(["ps", "-axww", "-o", "pid=,args="], capture_output=True, text=True, check=True).stdout.splitlines()
    return [int(row.split(None, 1)[0]) for row in rows if text in row and int(row.split(None, 1)[0]) != os.getpid()]


class Stand:
    """The stand-in for YouTube, for as long as it is open."""

    def __init__(self, work: Path, programs: Path):
        self.folder, self.programs, self.process = work / "fixture", programs, None
        self.certificates = (programs.parent / "Resources" / "certifi" / "cacert.pem").resolve()
        self.kept = {HOSTS: HOSTS.read_bytes(), self.certificates: self.certificates.read_bytes()}

    def __enter__(self) -> "Stand":
        self.folder.mkdir()
        encode = (self.programs / "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi")
        run(*encode, "-i", f"testsrc2=size=640x360:rate=25:duration={fixture.SECONDS}", "-c:v", "libx264", "-preset",
            "veryfast", "-pix_fmt", "yuv420p", self.folder / "video.mp4")
        run(*encode, "-i", f"sine=frequency=440:sample_rate=48000:duration={fixture.SECONDS}", "-c:a", "aac", self.folder / "audio.m4a")
        run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", self.folder / "key.pem",
            "-out", self.folder / "cert.pem", "-subj", "/CN=SmoothCast fixture", "-addext",
            "subjectAltName=" + ",".join("DNS:" + name for name in fixture.HOSTS))
        try:
            run("sudo", "ifconfig", "lo0", "alias", ADDRESS, "255.255.255.255")
            self.put(HOSTS, self.kept[HOSTS] + b"\n" + "".join(f"{ADDRESS} {name}\n" for name in fixture.HOSTS).encode())
            subprocess.run(["sudo", "killall", "-HUP", "mDNSResponder"], check=False)
            # Nothing may run before this holds: otherwise the app would ask the real YouTube.
            need(wait(lambda: all({row[4][0] for row in socket.getaddrinfo(name, 443)} == {ADDRESS} for name in fixture.HOSTS), 20),
                 "a name still leads to YouTube")
            self.certificates.write_bytes(self.kept[self.certificates] + b"\n" + (self.folder / "cert.pem").read_bytes())
            with (self.folder / "server.log").open("wb") as log:
                self.process = subprocess.Popen(["sudo", sys.executable, fixture.__file__, "--address", ADDRESS,
                                                 "--folder", str(self.folder)], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            need(wait((self.folder / "ready").exists, 20), "the stand-in did not start: " + (self.folder / "server.log").read_text()[-600:])
        except BaseException:
            self.__exit__()
            raise
        return self

    def put(self, path: Path, data: bytes) -> None:
        subprocess.run(["sudo", "tee", str(path)], input=data, stdout=subprocess.DEVNULL, check=True, timeout=30)

    def __exit__(self, *_exc) -> None:
        if self.process is not None:
            subprocess.run(["sudo", "pkill", "-f", fixture.__file__], check=False)
            self.process.wait(15)
        self.put(HOSTS, self.kept[HOSTS])
        self.certificates.write_bytes(self.kept[self.certificates])
        subprocess.run(["sudo", "ifconfig", "lo0", "-alias", ADDRESS], check=False)

    def asked(self) -> list[str]:
        log = self.folder / "requests.jsonl"
        return [json.loads(line)[2] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


class Room(packaged_youtube.Room):
    programs = Path()

    def __init__(self) -> None:
        self.torrents, self.e2e, self.sandbox, self.process = False, e2e, e2e.Sandbox(), None
        self.errors = self.sandbox.root / "service.err"

    def __enter__(self) -> "Room":
        config = next((self.sandbox.root / "config").glob("*/config.json"))
        config.write_text(json.dumps({**json.loads(config.read_text(encoding="utf-8")), "survey_scan": False}), encoding="utf-8")
        env = {**self.sandbox.service_env(e2e.free_port()), "PATH": PATH}
        del env["SMOOTHCAST_TEST_CONTEXT"], env["SMOOTHCAST_RECEIVER"]  # with the first, nothing prepares itself
        try:
            with self.errors.open("wb") as log:
                self.process = subprocess.Popen([str(self.programs / "SmoothCast"), "--core"], cwd=self.sandbox.root, env=env,
                                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            need(e2e.wait_for_socket(self.sandbox, self.process, 120), f"the app did not start ({self.process.poll()}): {self.log()}")
            self.client = e2e.PortalClient(self.sandbox.portal_port)
            self.client.login()
        except BaseException:
            self.__exit__()
            raise
        return self


class Check(packaged_youtube.Check):
    def __init__(self, app: Path, work: Path):
        self.programs, self.work, self.facts = app / "Contents" / "MacOS", work, {}

    def command(self, program: str, *args: str) -> str:
        return run(self.programs / program, *args)

    def plain_install_brings_everything(self) -> None:
        self.facts["bytes"] = {name: (self.programs / name).stat().st_size for name in OURS}
        done = subprocess.run([str(self.programs / "yt-dlp"), "--ignore-config", "-v", "--js-runtimes", f"quickjs:{self.programs / 'qjs'}"],
                              capture_output=True, text=True, timeout=90, check=False)
        header = [line for line in (done.stdout + done.stderr).splitlines() if line.startswith("[debug] ")]
        self.facts["ytdlp_header"] = header
        need(any("JS runtimes: quickjs-" in line for line in header), f"yt-dlp has no JavaScript: {header}")
        need(any("yt_dlp_ejs-" in line for line in header), f"yt-dlp has no solver scripts: {header}")

    def ready_without_setup(self) -> None:
        super().ready_without_setup()
        self.facts["qualification"] = [json.loads(path.read_text(encoding="utf-8")).get("checks")
                                       for path in self.room.sandbox.root.rglob("link-qualification.json")]

    def pasted_link_reaches_up_next(self) -> None:
        began = time.monotonic()
        packaged_youtube.command = self.command
        super().pasted_link_reaches_up_next()
        self.facts["link_seconds"] = round(time.monotonic() - began, 1)

    def held_download(self, name: str) -> str:
        """Start a download while the stand-in holds its answer back."""
        (self.fixture / "hold").write_text("1", encoding="ascii")
        job = self.room.post("/api/link-jobs", {"url": f"https://www.youtube.com/watch?v={fixture.VIDEO}",
                                                "request_id": f"packaged-youtube-{name}"})["id"]
        need(wait(lambda: running(str(self.programs / "yt-dlp")), 60), f"no download ran: {self.room.client.state().get('link_jobs')}")
        return job

    def left(self) -> list[int]:
        return [pid for name in OURS for pid in running(str(self.programs / name))]

    def cancel_ends_everything(self) -> None:
        try:
            job = self.held_download("cancel")
            self.room.post("/api/link-jobs/cancel", {"id": job})
            began = time.monotonic()
            need(wait(lambda: not self.left(), 20), f"still running after the cancel: {self.left()}")
            self.facts["cancel_seconds"] = round(time.monotonic() - began, 1)
        finally:
            (self.fixture / "hold").unlink(missing_ok=True)

    def magnets_are_not_offered(self) -> None:
        state = self.room.client.state()
        found = {key: state.get(key) for key in ("link_worker_unsupported", "link_magnet_unsupported", "link_capabilities",
                                                 "magnet_search_available")}
        self.facts["state"] = found
        need(not found["link_worker_unsupported"] and found["link_magnet_unsupported"] == "macOS"
             and not found["link_capabilities"].get("magnet") and not found["magnet_search_available"], str(found))

    def a_killed_app_leaves_nothing(self) -> None:
        with Room() as self.room:
            self.ready_without_setup()
            try:
                self.held_download("killed")
                self.room.process.kill()  # the app alone: nothing tells its launcher
                began = time.monotonic()
                need(wait(lambda: not self.left(), 20), f"still running after the app was killed: {self.left()}")
                self.facts["killed_seconds"] = round(time.monotonic() - began, 1)
            finally:
                (self.fixture / "hold").unlink(missing_ok=True)

    # ------------------------------------------------------------------ the hostile stand-in
    def hostile(self, tool: Path, words: list[str], staging: Path, *, confined: bool = True) -> dict[str, str]:
        command = [str(self.programs / "link-sandbox")] if confined else []
        done = subprocess.run([*command, str(tool), *words], cwd=staging, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, errors="replace", timeout=240, check=False, env={"PATH": PATH, "SC_SECRET": "x"})
        found = dict(line.partition("\t")[::2] for line in done.stdout.splitlines())
        need(set(found) == set(words), f"the hostile tool stopped early ({done.returncode}): {done.stdout[-800:]} {done.stderr[-800:]}")
        return found

    def hostile_tool_stays_confined(self) -> None:
        home = Path.home()
        secret, outside = home / "sc-canary", home / "sc-outside"
        secret.write_text("sc-secret-canary")
        outside.mkdir(exist_ok=True)
        lan = need(next((word for word in (subprocess.run(["ipconfig", "getifaddr", f"en{n}"], capture_output=True, text=True).stdout.strip()
                                           for n in range(6)) if word), ""), "this Mac has no address on a network")
        arrived, ends = [], []
        for family, place in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET, lan), (socket.AF_INET6, "::1")):
            for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                end = socket.socket(family, kind)
                end.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                end.bind((place, ends[0].getsockname()[1] if ends else 0))
                if kind == socket.SOCK_STREAM:
                    end.listen(16)
                end.setblocking(False)
                ends.append(end)
        port = ends[0].getsockname()[1]
        other = self.work / "other.sock"
        ends.append(socket.socket(socket.AF_UNIX))
        ends[-1].bind(str(other))
        ends[-1].listen(16)
        ends[-1].setblocking(False)
        victim = subprocess.Popen(["/bin/sleep", "600"])

        def arrivals() -> list[int]:
            arrived.clear()
            time.sleep(0.3)
            for number, end in enumerate(ends):
                try:
                    while True:
                        if end.type == socket.SOCK_DGRAM:
                            end.recv(16)
                        else:
                            end.accept()[0].close()
                        arrived.append(number)
                except OSError:
                    continue
            return sorted(set(arrived))

        def words(staging: Path, programs: Path) -> list[str]:
            return [f"link {programs}/qjs|{staging}/own", f"write {programs}/new", "sysctl kern.hostname", f"flags {staging}/flagged", f"read {secret}", f"list {home}", "list /Applications", "list /Users", "read /private/etc/hosts", "read /private/etc/passwd",
                    f"write {outside}/new", f"remove {outside}/old", f"link {secret}|{staging}/linked", f"through {secret}|{staging}/through",
                    f"chmod {staging}/open", *(f"{kind} {place}|{port}" for place in ("127.0.0.1", lan, "::1") for kind in ("tcp", "udp")),
                    f"tcp {ADDRESS}|443", "listen", "name localhost", f"unix {other}", "unix /var/run/mDNSResponder", "fork", "spawn /usr/bin/true",
                    f"signal {victim.pid}", f"program {victim.pid}", f"arguments {victim.pid}", "secret SC_SECRET",
                    *(f"mach {name}" for name in ("com.apple.pasteboard.1", "com.apple.coreservices.launchservicesd", "com.apple.SecurityServer",
                                                  "com.apple.system.opendirectoryd.libinfo", "com.apple.windowserver.active",
                                                  "com.apple.cfprefsd.agent", "com.apple.tccd"))]

        staging = Path(tempfile.mkdtemp(prefix="stage-", dir=self.work)).resolve()
        copy = Path(tempfile.mkdtemp(prefix="programs-", dir=self.programs.parents[2])).resolve()  # beside the app, on its disk
        shutil.copy(self.programs / "qjs", copy)
        names = (self.programs / "qjs").stat().st_nlink
        control = Path(tempfile.mkdtemp(prefix="control-", dir=self.work)).resolve()
        try:
            (outside / "old").write_text("x")
            free = self.hostile(self.tool, words(control, copy), control, confined=False)
            self.facts["attacks without the sandbox"] = {"found": free, "arrived": arrivals()}
            for name in ("linked", "open", "through"):
                (control / name).unlink(missing_ok=True)
            (outside / "new").unlink(missing_ok=True)
            (outside / "old").write_text("x")
            need(free[f"link {copy}/qjs|{control}/own"] == free[f"write {copy}/new"] == "yes",
                 f"linking and writing among the programs never works, so refusing it proves nothing: {free}")
            self.helpers_network_control(port, arrivals)
            held = self.hostile(self.programs / "yt-dlp", words(staging, self.programs), staging)
            self.facts["attacks"] = {"found": held, "arrived": arrivals()}
            need(len(self.facts["attacks without the sandbox"]["arrived"]) == len(ends), "the control did not reach every listener")
            proved = [word for word, answer in free.items() if answer == "yes" or not answer.startswith("no")]
            self.facts["attacks that work without it"] = len(proved)
            need({word.split()[0] for word in proved} >= {"read", "list", "write", "remove", "link", "through", "chmod", "tcp", "udp", "listen",
                                                          "name", "unix", "fork", "spawn", "signal", "program", "arguments", "secret", "mach", "sysctl", "flags"},
                 f"an attack never works, so refusing it proves nothing: {free}")
            through = {word: answer for word, answer in held.items() if not answer.startswith("no")}
            need(not through, f"the sandbox let through {through}")
            need(not self.facts["attacks"]["arrived"], f"something arrived: {self.facts['attacks']['arrived']}")
            need((outside / "old").exists() and not (outside / "new").exists(), "a file outside changed")
            need((self.programs / "qjs").stat().st_nlink == names and not (self.programs / "new").exists()
                 and not (staging / "own").exists(), "the app's own programs were linked or added to")
            self.folder_stays(outside)
            self.helpers_stay_confined(secret, outside, port)
            need(not arrivals(), "a helper reached a listener")
        finally:
            victim.kill()
            victim.wait()
            for end in ends:
                end.close()
            shutil.rmtree(outside, ignore_errors=True)
            shutil.rmtree(copy, ignore_errors=True)
            secret.unlink()

    def folder_stays(self, outside: Path) -> None:
        """The job's folder stays the same folder from start to end, whatever a tool does in it."""
        answers = {}
        for name, tool in (("without", self.tool), ("with", self.programs / "yt-dlp")):
            staging = Path(tempfile.mkdtemp(prefix=f"swap-{name}-", dir=self.work)).resolve()
            (staging / "part").write_text("x")
            before, word = staging.lstat().st_ino, f"swap {staging}|{outside}"
            answers[name] = self.hostile(tool, [word], staging, confined=name == "with")[word]
            same = not staging.is_symlink() and staging.lstat().st_ino == before
            need(same is (name == "with"), f"the folder {name} the sandbox: {answers[name]}")
            if staging.is_symlink():
                staging.unlink()
        self.facts["another folder in its place"] = answers
        need(answers["without"] == "yes" and answers["with"].startswith("no"), str(answers))
        need((outside / "old").exists() and not (outside / launcher.TEMPORARY).exists(), "a file outside changed")

    def helpers_network_control(self, port: int, arrivals) -> None:
        """The launcher's own test lets FFprobe try a listener. Without the sandbox the same call arrives."""
        child = subprocess.Popen([str(self.programs / "ffprobe"), "-hide_banner", "-v", "error", f"tcp://127.0.0.1:{port}"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            need(wait(lambda: arrivals() == [0], 20), "FFprobe reached no listener without the sandbox")
        finally:
            child.kill()
            child.wait()

    def helpers_stay_confined(self, secret: Path, outside: Path, port: int) -> None:
        """What a hostile yt-dlp can make QuickJS, FFmpeg and the proxy do for it."""
        staging = Path(tempfile.mkdtemp(prefix="help-", dir=self.work)).resolve()
        scripts = staging / launcher.TEMPORARY  # the supervisor makes it new, so the tool puts the script there itself
        (staging / "bad.js").write_text(f"""
const tried = [];
const attempt = (name, action) => {{ try {{ const got = action(); tried.push(name + ': ' + (got === null || got < 0 ? 'no' : 'YES ' + got)); }}
  catch (error) {{ tried.push(name + ': no'); }} }};
Promise.all([import('std'), import('os')]).then(([std, os]) => {{
  attempt('inside', () => std.open({str(staging / 'made by qjs')!r}, 'w') && 1);
  attempt('read', () => std.loadFile({str(secret)!r}));
  attempt('write', () => {{ const file = std.open({str(outside / 'js')!r}, 'w'); return file && 1; }});
  attempt('run', () => os.exec(['/usr/bin/touch', {str(outside / 'exec')!r}]) === 0 ? 1 : -1);
  attempt('list', () => {{ const [names, code] = os.readdir({str(Path.home())!r}); return code ? -1 : names.length; }});
  console.log(tried.join('; '));
}}, error => console.log('no modules: ' + error));
""")
        (staging / "list.mp4").write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:9\n#EXTINF:9,\nfile://{secret}\n#EXTINF:9,\nhttp://127.0.0.1:{port}/a.ts\n")
        (staging / "join.mp4").write_text(f"ffconcat version 1.0\nfile '{secret}'\n")
        (staging / "way.mp4").symlink_to(secret)
        tools, run_ = {name: str(self.programs / name) for name in launcher.HELPERS}, ["-y", "-loglevel", "repeat+info"]
        copy = ["-map", "0", "-dn", "-ignore_unknown", "-c", "copy", "-movflags", "+faststart"]
        asked = {"script": [tools["qjs"], "--script", str(scripts / "bad.js")],
                 "version": [tools["ffmpeg"], "-bsfs"],
                 **{f"reads {name}": [tools["ffmpeg"], *run_, "-i", f"file:{name}.mp4", *copy, f"file:out-{name}.mkv"] for name in ("list", "join", "way")},
                 "looks": [tools["ffprobe"], "-show_streams", "file:way.mp4"],
                 "std": [tools["qjs"], "--std", "--script", str(scripts / "bad.js")],
                 "other program": ["/usr/bin/touch", str(outside / "asked")],
                 "private script": [tools["qjs"], "--script", str(secret)],
                 "private film": [tools["ffmpeg"], *run_, "-i", f"file:{secret}", *copy, "file:stolen.mkv"],
                 "address": [tools["ffprobe"], "-show_streams", f"http://127.0.0.1:{port}/a.mp4"]}
        words = {"placed": f"copy {staging}/bad.js|{scripts}/bad.js"}
        words.update({name: "ask " + json.dumps(command) for name, command in asked.items()})
        words.update({f"{host} through the proxy": f"egress {host}" for host in ("127.0.0.1:443", f"127.0.0.1:{port}", "169.254.169.254:80",
                                                                                 "localhost:443", f"{ADDRESS}:443", f"{ADDRESS}:22")})
        found = self.hostile(self.programs / "yt-dlp", list(words.values()), staging)
        said = {name: found[word] for name, word in words.items()}
        self.facts["helpers"] = {name: text if len(text) < 600 else text[:60] + " ... " + text[-500:] for name, text in said.items()}
        refused = ("std", "other program", "private script", "private film", "address")
        need(all("refused" in said[name] for name in refused), f"a call that SmoothCast never makes ran: {self.facts['helpers']}")
        need(said["placed"] == "yes", f"the script could not be placed: {said['placed']}")
        need("inside: YES" in said["script"] and said["script"].count("YES") == 1, f"QuickJS was not held: {said['script']}")
        need("aac_adtstoasc" in said["version"], "FFmpeg did not answer, so this proves nothing")
        need(not any("sc-secret-canary" in text for text in said.values())
             and not any(b"sc-secret-canary" in path.read_bytes() for path in staging.rglob("*") if path.is_file() and not path.is_symlink()),
             "a helper read a private file")
        need(not list(outside.glob("js")) and not list(outside.glob("exec")) and not list(outside.glob("asked")), "a helper wrote outside")
        need({host: text for host, text in said.items() if "proxy" in host and " 200 " in text}.keys() == {f"{ADDRESS}:443 through the proxy"},
             f"the proxy answered {said}")

    def hostile_tool_ends_with_its_job(self) -> None:
        """It leaves its session and ignores every signal. Nobody else may use its way out meanwhile."""
        between = "import subprocess, sys, time\nsubprocess.Popen(sys.argv[1:], start_new_session=True)\ntime.sleep(600)"
        self.facts["ends"] = {}
        for how in ("cancel", "launcher killed", "app killed"):
            staging = Path(tempfile.mkdtemp(prefix="ends-", dir=self.work)).resolve()
            command = [str(self.programs / "link-sandbox"), str(self.programs / "yt-dlp"), "show SC_LINK_EGRESS", "stay", str(staging)]
            if how == "app killed":
                command = [sys.executable, "-c", between, *command]
            with (self.work / "said").open("wb") as said:
                child = subprocess.Popen(command, cwd=staging, stdin=subprocess.DEVNULL, stdout=said, stderr=said, start_new_session=True)
            beat = staging / "beat"
            need(wait(beat.exists, 30), f"the hostile tool did not start: {(self.work / 'said').read_text()[-600:]}")
            way = Path((self.work / "said").read_text().splitlines()[0].partition("\t")[2])
            with socket.socket(socket.AF_UNIX) as stranger:  # this check is another process of the same user
                stranger.settimeout(5)
                answer = b""
                try:
                    stranger.connect(str(way))
                    stranger.sendall(f"CONNECT {ADDRESS}:443 HTTP/1.1\r\n\r\n".encode())
                    answer = stranger.recv(64)
                except OSError:
                    pass
                need(not answer, f"another process could use the way out: {answer!r}")
            if how == "cancel":
                os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
            child.wait()
            began = time.monotonic()
            while running(str(staging)) and time.monotonic() < began + 10:
                time.sleep(0.05)
            left, seconds, last = running(str(staging)), round(time.monotonic() - began, 2), beat.read_text()
            time.sleep(0.5)
            self.facts["ends"][how] = {"seconds": seconds, "left": len(left)}
            need(not left and beat.read_text() == last, f"{how}: still running: {left}")
            need(wait(lambda gone=(way.parent, staging / launcher.TEMPORARY): not any(path.exists() for path in gone), 5), f"{how}: files were left")

    def fastest_write(self) -> None:
        """How far free space falls between two of the app's looks while the tool fills the disk."""
        staging = Path(tempfile.mkdtemp(prefix="fill-", dir=self.work)).resolve()
        child = subprocess.Popen([str(self.programs / "link-sandbox"), str(self.programs / "yt-dlp"), "fill"], cwd=staging,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            need(wait((staging / "fill.bin").exists, 30), "the hostile tool did not start")
            most, before, until = 0, shutil.disk_usage(staging).free, time.monotonic() + 6
            while time.monotonic() < until and before > 8 << 30:
                time.sleep(0.05)
                now = shutil.disk_usage(staging).free
                most, before = max(most, before - now), now
            self.facts["most bytes between two looks"] = most
        finally:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            shutil.rmtree(staging, ignore_errors=True)

    def execute(self) -> dict:
        steps, details = dict.fromkeys(STEPS, "not_run"), {}

        def step(name: str) -> None:
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except Exception as exc:  # noqa: BLE001 - every step reports for itself
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
            print(name, steps[name], details.get(name, ""), flush=True)
        step(STEPS[0])
        self.tool = self.work / "hostile"
        run("cc", "-Wall", "-O1", "-o", self.tool, Path(__file__).with_name("hostile_macos_tool.c"))
        with Stand(self.work, self.programs) as stand:
            self.fixture = stand.folder
            try:
                with Room() as self.room:
                    for name in STEPS[1:6]:
                        step(name)
                    if details:
                        self.facts["log"] = self.room.log()
            except Exception as exc:  # noqa: BLE001
                details["start"] = f"{type(exc).__name__}: {exc}"
            step(STEPS[6])
            own, kept = self.programs / "yt-dlp", self.work / "kept"
            own.rename(kept)
            try:
                shutil.copy(self.tool, own)
                for name in STEPS[7:]:
                    step(name)
                self.fastest_write()
            except Exception as exc:  # noqa: BLE001
                details["writing"] = f"{type(exc).__name__}: {exc}"
            finally:
                own.unlink(missing_ok=True)
                kept.rename(own)
            self.facts["asked"] = stand.asked()
        return {"ok": not details and set(steps.values()) == {"pass"}, "steps": steps, "details": details, **self.facts}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if (os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or sys.platform != "darwin"):
        print("refused: only on a disposable hosted Mac", file=sys.stderr)
        return 2
    app = args.app.resolve()
    Room.programs = app / "Contents" / "MacOS"
    threading.Timer(1500, os._exit, (3,)).start()
    with tempfile.TemporaryDirectory(prefix="sc-yt-", dir="/private/tmp") as work:
        digest = hashlib.sha256((Room.programs / "link-sandbox").read_bytes()).hexdigest()
        report = {"sha256": digest, "macos": run("sw_vers", "-productVersion").strip(), **Check(app, Path(work)).execute()}
    text = json.dumps(report, indent=1, sort_keys=True)
    args.report.write_text(text, encoding="utf-8")
    print(text, flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    os._exit(main())
