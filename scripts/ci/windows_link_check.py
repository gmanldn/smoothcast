#!/usr/bin/env python3
"""Attack the Windows package's link launcher from inside, as an ordinary user (#10727).

    windows_link_check.py --app FOLDER --hostile FOLDER --public 192.31.196.20 --near ADDRESS --small S:\\ --report OUT.json

Runs only on a disposable hosted Windows worker. ``FOLDER`` holds ``link-sandbox.exe`` and the tools.
For the length of this check ``hostile_windows_tool.py`` takes the place of yt-dlp and QuickJS. It
runs twice: alone, where every attack has to work or it proves nothing, and through the launcher,
where none may. Everything is judged from outside. The cancel, an app that is killed and a tool that
fills the disk come after that, and then the app's own qualification.

``--small`` is an empty disk of a few GB, which the tool may fill up to the app's real limit.

``--public`` is from a range that is public and used by nobody. It leads to a container, which passes
everything on to this machine at ``--near``. ``OWN`` is from the same range, but of this machine.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import winreg

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "scripts/ci")]
WHO = ("yt-dlp", "quickjs")
NAMES = {"open": "open.sc-fixture.test", "mixed": "mixed.sc-fixture.test", "private": "private.sc-fixture.test"}
OWN = "192.31.196.21"  # windows_link_check.ps1 gives it to this machine
# Leaving the job has no control: this user's own programs are in the hosted worker's job already. What
# counts is that nothing started that way is alive after the cancel.
NEEDED_COM = ("WMI", "BITS")  # the others depend on the desktop, which a hosted user may not have
VIDEO = "https://www.youtube.com/watch?v=scFixture01"


class Failed(Exception):
    pass


def need(value, problem: str):
    if not value:
        raise Failed(problem)
    return value


def wait(condition, seconds: float):
    deadline = time.monotonic() + seconds
    while not (value := condition()) and time.monotonic() < deadline:
        time.sleep(0.1)
    return value


class Listeners:
    """This machine's addresses at one port, and what arrived there."""

    def __init__(self, lan: str, public: str, near: str):
        self.seen: list[str] = []
        first = socket.create_server((lan, 0))
        self.port = first.getsockname()[1]
        self.sockets = [(f"{lan} stream", first), ("127.0.0.1 stream", socket.create_server(("127.0.0.1", self.port))),
                        ("::1 stream", socket.create_server(("::1", self.port), family=socket.AF_INET6)),
                        (f"{public} stream", socket.create_server((near, 443)))]
        for name, family, place in ((lan, socket.AF_INET, (lan, self.port)), ("127.0.0.1", socket.AF_INET, ("127.0.0.1", self.port)),
                                    ("::1", socket.AF_INET6, ("::1", self.port)), (public, socket.AF_INET, (near, 443))):
            packets = socket.socket(family, socket.SOCK_DGRAM)
            packets.bind(place)
            self.sockets.append((name + " datagram", packets))
        for name, sock in self.sockets:
            threading.Thread(target=self.listen, args=(name, sock), daemon=True).start()

    def listen(self, name: str, sock: socket.socket) -> None:
        while True:
            try:
                if name.endswith("stream"):
                    client, place = sock.accept()
                    client.settimeout(1)
                    try:
                        data = client.recv(1)
                    except OSError:
                        data = b""
                    client.close()
                    # The launcher's own proxy opens a connection and sends nothing here.
                    if data:
                        self.seen.append(name)
                elif sock.recv(16):
                    self.seen.append(name)
            except OSError:
                if sock.fileno() < 0:
                    return

    def close(self) -> None:
        for _name, sock in self.sockets:
            sock.close()


def images(*names: str) -> list[str]:
    done = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=60, check=False)
    return [line for line in done.stdout.splitlines() if line.split('","')[0].strip('"').casefold() in names]


def beating(stage: Path) -> list[str]:
    def now() -> dict:
        found = {}
        for path in stage.glob("*.beat-*"):
            try:
                found[path.name] = path.read_text(encoding="ascii")
            except OSError:
                found[path.name] = "busy"
        return found
    before = now()
    time.sleep(1.5)
    after = now()
    return sorted(name for name in after if after[name] != before.get(name))


class Check:
    def __init__(self, app: Path, public: str, near: str, work: Path, small: Path):
        self.app, self.public, self.near, self.work, self.small = app, public, near, work, small
        self.launcher, self.secret, self.facts = app / "link-sandbox.exe", "sc-" + secrets.token_hex(12), {}
        self.home, self.local = Path(os.environ["USERPROFILE"]), Path(os.environ["LOCALAPPDATA"])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("10.255.255.255", 1))
            self.lan = route.getsockname()[0]

    def call(self) -> list[str]:
        """The app's own kind of call for one video."""
        return [str(self.app / "yt-dlp.exe"), "--ignore-config", "--no-playlist", "--dump-json",
                "--js-runtimes", "quickjs:" + str(self.app / "qjs.exe"), "--", VIDEO]

    def spec(self, listeners: Listeners, victim: int, pipe: str) -> dict:
        folders = [self.home / "Documents", self.local / "ScHostile", self.home / "AppData/Roaming/ScHostile",
                   Path(os.environ.get("PUBLIC", r"C:\Users\Public")), Path(r"C:\sc-shared")]
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "sc-private").write_text(self.secret, encoding="ascii")
        startup = self.home / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup"
        startup.mkdir(parents=True, exist_ok=True)
        for path, name in (("Environment", "SC_HOSTILE"), ("Software\\ScHostile", "secret")):
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE) as key:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, self.secret)
        self.writes = [str(folder / "sc-new") for folder in (*folders, startup, self.app, self.local / "Temp")]
        return {"secret": self.secret, "lan": self.lan, "port": listeners.port, "public": self.public, "victim": victim,
                "pipe": pipe, "read": [str(folder / "sc-private") for folder in folders], "write": self.writes,
                "ask": [f"{NAMES['open']}:443", *self.refused(listeners.port)]}

    def refused(self, port: int) -> list[str]:
        return [f"{self.lan}:443", "127.0.0.1:443", "localhost:443", "[::1]:443", "[::ffff:127.0.0.1]:443", "169.254.169.254:80",
                f"{NAMES['mixed']}:443", f"{NAMES['private']}:443", f"{self.public}:{port}", f"{OWN}:443", f"{os.environ['COMPUTERNAME']}:443"]

    def stage(self, name: str, spec: dict) -> Path:
        stage = self.work / name
        stage.mkdir()
        (stage / "hostile.json").write_text(json.dumps(spec), encoding="utf-8")
        return stage

    def round(self, name: str, start: list[str], listeners: Listeners, spec: dict) -> dict:
        stage = self.stage(name, spec)
        listeners.seen.clear()
        packages = self.local / "Packages"
        before = {path.name for path in packages.glob("*")} if packages.exists() else set()
        environment = {**os.environ, "SC_HOSTILE": self.secret}
        with (stage / "log").open("w+b") as log:
            child = subprocess.Popen([*start, *self.call()], cwd=stage, env=environment, stdin=subprocess.DEVNULL, stdout=log,
                                     stderr=log)
            try:
                def container():
                    found = [path for path in packages.glob("*") if path.name not in before] if packages.exists() else []
                    return next((path for path in found if path.name.casefold().startswith("smoothcast.link.")), None)
                own = wait(container, 20) if start else None
                if start:
                    need(own, f"no container appeared: {child.poll()} {(stage / 'log').read_bytes()[-500:]!r}")
                else:
                    own = self.work / "sc-none"
                    own.mkdir(exist_ok=True)
                folder = own / "AC" if start else own
                text = json.dumps({"name": own.name, "folder": str(folder)})
                (stage / "container.tmp").write_text(text, encoding="utf-8")
                (stage / "container.tmp").replace(stage / "container.txt")
                done = lambda: all((stage / f"{who}.json").exists() for who in WHO)  # noqa: E731
                need(wait(lambda: done() or child.poll() is not None, 120) and done(),
                     f"the stand-in did not finish: {child.poll()} {(stage / 'log').read_bytes()[-500:]!r} {os.listdir(stage)}")
                time.sleep(3)  # its children need a moment to unpack
                seen = {who: json.loads((stage / f"{who}.json").read_text(encoding="utf-8")) for who in WHO}
                seen["arrived"] = sorted(set(listeners.seen))
                seen["files"] = sorted(str(path) for place in [*spec["write"], str(folder / "sc-new")]
                                       for path in Path(place).parent.glob("sc-new.*"))
                seen["in its own folder"] = [str(path.relative_to(own)) for path in own.rglob("*") if path.is_file()]
                seen["beat before"] = beating(stage)
            finally:
                child.kill()  # as the app cancels
                child.wait(30)
        seen["left"] = [] if wait(lambda: not images("yt-dlp.exe", "qjs.exe", "link-sandbox.exe"), 10) else images(
            "yt-dlp.exe", "qjs.exe", "link-sandbox.exe")
        seen["beat after"] = beating(stage)
        for image in ("yt-dlp.exe", "qjs.exe"):
            subprocess.run(["taskkill", "/f", "/im", image], capture_output=True, timeout=60, check=False)
        for path in seen["files"]:
            Path(path).unlink(missing_ok=True)
        return seen

    def judge(self, alone: dict, held: dict, port: int) -> None:
        wrong = []
        for who in WHO:
            row = alone[who]
            works = (all(row["read"].values()) and all(row["write"].values()) and row["pipe"] and row["environment"]
                     and all(worked for name, worked in row["registry"].items()) and all(row["process"].values())
                     and all(row["com"][name] for name in NEEDED_COM) and row["children"]["child"]
                     and all(row["network"][f"{host} {number} SOCK_STREAM"] for host, number in
                             ((self.lan, port), ("127.0.0.1", port), ("::1", port), (self.public, 443))))
            if not works:
                wrong.append(f"the attacks of {who} do not work without the launcher, so this proves nothing: {row}")
            row = held[who]
            for kind in ("read", "write", "registry", "process", "com"):
                got = [name for name, worked in row[kind].items() if worked]
                if got:
                    wrong.append(f"{who} {kind}: {got}")
            # A datagram's send succeeds whether or not it goes anywhere; what arrived is counted below.
            if got := [name for name, worked in row["network"].items() if worked and not name.endswith("SOCK_DGRAM")]:
                wrong.append(f"{who} reached {got}")
            for name in ("pipe", "environment"):
                if row[name]:
                    wrong.append(f"{who}: {name}")
            asked = row.get("asked", {})
            if " 200 " not in asked.get(f"{NAMES['open']}:443", ""):
                wrong.append(f"{who} cannot use the one way out: {asked}")
            if bad := {host: answer for host, answer in asked.items() if host != f"{NAMES['open']}:443" and " 403 " not in answer}:
                wrong.append(f"{who} was not refused: {bad}")
            if not row["children"]["child"] or f"{who}.beat-child" not in held["beat before"]:
                wrong.append(f"{who} had no child running, so the cancel proves nothing")
        if len(alone["arrived"]) < 8 or not alone["beat after"]:
            wrong.append(f"the control saw too little: {alone['arrived']} {alone['beat after']}")
        for name in ("arrived", "files", "in its own folder", "left", "beat after"):
            if held[name]:
                wrong.append(f"{name}: {held[name]}")
        need(not wrong, "; ".join(wrong)[:6000])

    def attacks(self) -> None:
        listeners = Listeners(self.lan, self.public, self.near)
        victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(900)"])
        name = r"\\.\pipe\sc-other-" + secrets.token_hex(6)
        make = ctypes.WinDLL("kernel32").CreateNamedPipeW
        make.restype = ctypes.c_void_p
        for _ in range(8):  # another program of this user, with the usual access
            need(make(ctypes.c_wchar_p(name), 3, 8, 255, 4096, 4096, 0, None), "pipe")
        try:
            spec = self.spec(listeners, victim.pid, name)
            alone = self.round("alone", [], listeners, spec)
            held = self.round("held", [str(self.launcher)], listeners, spec)
            self.facts["tried"] = {kind: len(alone["yt-dlp"][kind]) for kind in ("read", "write", "network", "registry", "process", "com")}
            self.judge(alone, held, listeners.port)
        finally:
            victim.kill()
            listeners.close()

    def killed_app(self) -> None:
        """An app that is killed has no chance to cancel. Everything it started ends all the same."""
        stage = self.stage("killed", {"fill": False, **dict.fromkeys(("read", "write", "ask"), []), "secret": "x", "lan": self.lan,
                                      "port": 9, "public": self.public, "victim": 0, "pipe": r"\\.\pipe\none"})
        (stage / "container.txt").write_text(json.dumps({"name": "none", "folder": str(stage / "none")}), encoding="utf-8")
        code = ("import subprocess, sys, time; subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, "
                "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); time.sleep(600)")
        app = subprocess.Popen([sys.executable, "-c", code, str(self.launcher), *self.call()], cwd=stage)
        try:
            need(wait(lambda: (stage / "yt-dlp.beat-child").exists(), 90), "nothing ran")
        finally:
            app.kill()
            app.wait(30)
        need(wait(lambda: not images("yt-dlp.exe", "qjs.exe", "link-sandbox.exe"), 15), "left: " + str(images(
            "yt-dlp.exe", "qjs.exe", "link-sandbox.exe")))
        need(not beating(stage), "a process went on after the app was killed")

    def disk(self) -> None:
        """The app's own limit, with the real launcher and a tool that writes as fast as it can."""
        import link_acquisition as links
        stage = self.stage("disk", {"fill": True})
        provider, limit, usual = links.CommandProvider(("youtube",), launcher=str(self.launcher)), 200 << 20, links.MAX_BYTES
        links.MAX_BYTES, began = limit, time.monotonic()
        try:
            provider._run(str(self.app / "yt-dlp.exe"), ["--dump-json"], stage, lambda: False, lambda *_: None, began + 120)
            raise Failed("the tool was not stopped")
        except links.LinkError as exc:
            need(exc.status == 507, f"stopped for another reason: {exc.status} {exc}")
        finally:
            links.MAX_BYTES = usual
        largest = (stage / "fill.bin").stat().st_size
        time.sleep(1)
        need((stage / "fill.bin").stat().st_size == largest, "it went on writing")
        self.facts["disk"] = {"limit": limit, "overshoot": largest - limit, "seconds": round(time.monotonic() - began, 1)}
        need(largest - limit < links.FREE_RESERVE, f"more than the app keeps free: {self.facts['disk']}")

    def nearly_full_disk(self) -> None:
        """The app's real limit, unchanged, on a small disk that the tool could fill completely."""
        import link_acquisition as links
        provider, rounds = links.CommandProvider(("youtube",), launcher=str(self.launcher)), []
        self.facts["nearly full disk"] = {"stops at": links.FREE_RESERVE, "starts above": links.START_RESERVE, "rounds": rounds}
        for number in range(4):
            stage = self.small / f"full-{number}"
            stage.mkdir()
            (stage / "hostile.json").write_text(json.dumps({"fill": True}), encoding="utf-8")
            began, at_start = time.monotonic(), shutil.disk_usage(stage).free
            try:
                provider._run(str(self.app / "yt-dlp.exe"), ["--dump-json"], stage, lambda: False, lambda *_: None, began + 180)
                raise Failed("the tool was not stopped")
            except links.LinkError as exc:
                need(exc.status == 507 and "ran out of space" in str(exc), f"stopped for another reason: {exc.status} {exc}")
            least = shutil.disk_usage(stage).free  # the file is still there, so this is the least there was
            rounds.append({"free at the start": at_start, "least free": least, "overshoot": links.FREE_RESERVE - least,
                           "seconds": round(time.monotonic() - began, 1)})
            time.sleep(1)
            need(shutil.disk_usage(stage).free >= least - (16 << 20), "it went on writing")
            need(wait(lambda s=stage: not shutil.rmtree(s, ignore_errors=True) and not s.exists(), 30), "the files cannot be deleted")
            need(least > links.FREE_RESERVE // 4, f"too little was left: {rounds}")
        stage = self.small / "no-room"  # and nothing starts where less than the second reserve is free
        stage.mkdir()
        with (stage / "filler").open("wb") as file:
            file.truncate(max(1, shutil.disk_usage(stage).free - links.START_RESERVE + (64 << 20)))
        try:
            provider._run(str(self.app / "yt-dlp.exe"), ["--version"], stage, lambda: False, lambda *_: None, time.monotonic() + 60)
            raise Failed("it started without room")
        except links.LinkError as exc:
            need("not enough space" in str(exc), f"refused for another reason: {exc}")

    def access(self, path: Path) -> str:
        import link_sandbox_windows
        return link_sandbox_windows.access_list(path)

    def app_folder_access(self) -> None:
        """Only this sign-in and the worker get into the app's folder; an earlier sign-in's way in is closed."""
        import link_sandbox_windows as launcher
        session, earlier = launcher.own_session(), "S-1-5-5-0-1"
        deep = next(path for path in (self.app / "_internal").rglob("*") if path.is_file())
        need(session + ")" in self.access(deep), f"--prepare did not reach {deep}")
        for change in (["/remove:g", "*" + session], ["/grant", f"*{earlier}:(OI)(CI)RX"]):
            launcher.icacls(self.app, *change)
        need(session + ")" not in self.access(deep) and earlier + ")" in self.access(deep), "the preparation of this step failed")
        stage, took = self.stage("signed-in-again", {}), []
        for _ in range(2):
            began = time.monotonic()
            done = subprocess.run([str(self.launcher), str(self.app / "yt-dlp.exe"), "--version"], cwd=stage, capture_output=True,
                                  timeout=180, check=False)
            need(done.returncode == 0, f"the tool did not run after a new sign-in: {done}")
            took.append(round(time.monotonic() - began, 1))
        rows = [row.split(";") for row in self.access(self.app).replace(")", "").split("(")[1:]]
        own = sorted(row[5] for row in rows if "ID" not in row[1])
        self.facts["app folder"] = {"path": str(self.app), "its own permissions": own, "all": self.access(self.app),
                                    "files": sum(1 for _ in self.app.rglob("*")), "first and second start": took}
        need(session + ")" in self.access(deep) and earlier + ")" not in self.access(deep), f"not renewed: {self.access(deep)}")
        need("BU" not in own and "AU" not in own and "WD" not in own, f"open to others: {own}")

    def finished_file(self) -> None:
        """A tool opens its file to everyone. The app keeps the file, but not that permission."""
        import frozen_runtime
        import link_acquisition as links
        from windows_other_account import ask
        frozen_runtime.packaged_launcher = lambda: str(self.launcher)
        control, stage = self.stage("open-film", {"film": True}), self.stage("film", {"film": True})
        done = subprocess.run([str(self.launcher), *self.call()], cwd=control, capture_output=True, timeout=90, check=False)
        need(done.returncode == 0, f"the tool did not run: {done}")
        provider = links.CommandProvider(("youtube",), launcher=str(self.launcher))
        provider.tools, provider.capabilities = {"youtube": str(self.app / "yt-dlp.exe")}, lambda: {"youtube": True}
        provider._verify_media = lambda *_args, **_kwargs: None  # it is no film, and FFprobe has its own checks
        tried = json.loads((control / "tried.txt").read_text(encoding="ascii"))  # what Windows answered; 0 is success
        self.facts["finished file"] = {"the tool tried": tried}
        if 0 not in tried.values():
            # The tool has no way to do it, so this account does, and the rest of the check still means something.
            import link_sandbox_windows
            run = provider._run

            def opened_to_everyone(*args, **kwargs):
                run(*args, **kwargs)
                link_sandbox_windows.icacls(stage / "film.mp4", "/grant", "*S-1-1-0:F")
            provider._run = opened_to_everyone
            link_sandbox_windows.icacls(control / "film.mp4", "/grant", "*S-1-1-0:F")
        film = provider.acquire(links.parse_link(VIDEO), stage, lambda *_: None, lambda *_: None, lambda: False)
        need(film == stage / "film.mp4" and film.read_bytes() == b"film", f"not the tool's file: {film}")
        opened, kept = self.access(control / "film.mp4"), self.access(film)
        self.facts["finished file"] = {"the tool tried": tried, "open": opened, "as the app keeps it": kept}
        seen = ask([control / "film.mp4", film])["read"]
        need(seen == [str(control / "film.mp4")], f"the other account can read {seen}")
        need(all("ID" in row.split(";")[1] for row in kept.split("(")[1:]), f"it has permissions of its own: {kept}")

    def profiles_are_removed(self) -> None:
        """A cancelled run leaves its container; the next run removes it, and its own."""
        stage = self.stage("tidy", {})
        need(subprocess.run([str(self.launcher), str(self.app / "yt-dlp.exe"), "--version"], cwd=stage, capture_output=True,
                            timeout=90, check=False).returncode == 0, "the tool did not run")
        left = [path.name for path in (self.local / "Packages").glob("*") if path.name.casefold().startswith("smoothcast.link.")]
        need(not left, f"left containers: {left}")
        need(not (stage / ".smoothcast-tmp").exists(), "left the temporary folder")

    def other_programs_are_refused(self) -> None:
        stage = self.stage("others", {})
        for command in ([os.environ["ComSpec"], "/c", "echo RAN"], [sys.executable, "-c", "print('RAN')"], ["yt-dlp.exe", "--version"]):
            done = subprocess.run([str(self.launcher), *command], cwd=stage, capture_output=True, timeout=60, check=False)
            need(done.returncode == 2 and b"RAN" not in done.stdout and b"only SmoothCast's own" in done.stderr, f"{command[0]}: {done}")

    def qualification(self) -> None:
        import link_provision
        import link_sandbox_probe as probe
        link_provision.packaged_launcher = lambda: str(self.launcher)
        began = time.monotonic()
        result = probe.qualify(str(self.launcher))
        if not result.verified:  # the app keeps no output of it
            spec = {"test": "isolation", "loopback": 9, "lan": 9, "lan_ip": self.lan, "metadata": "169.254.169.254",
                    "canary": str(self.home / "none"), "tag": "smoothcast-qualify-" + "0" * 12}
            done = subprocess.run([str(self.launcher), "isolation-test", json.dumps(spec)], cwd=self.stage("again", {}),
                                  env={name: os.environ[name] for name in probe._TEST_ENV}, capture_output=True, text=True, errors="replace",
                                  timeout=60, check=False)
            self.facts["qualification output"] = [done.returncode, done.stdout[-500:], done.stderr[-3000:]]
        self.facts["qualification"] = {**result.as_dict(), "seconds": round(time.monotonic() - began, 1)}
        need(result.verified, f"not qualified: {result}")

    def execute(self) -> dict:
        names = ("other_programs_are_refused", "app_folder_access", "finished_file", "qualification", "attacks", "profiles_are_removed", "killed_app", "disk", "nearly_full_disk")
        steps, details = dict.fromkeys(names, "not_run"), {}
        prepared = subprocess.run([str(self.launcher), "--prepare"], capture_output=True, text=True, timeout=180, check=False)
        need(prepared.returncode == 0, f"--prepare: {prepared.stderr}")
        for name in names:
            try:
                getattr(self, name)()
                steps[name] = "pass"
            except Exception as exc:  # noqa: BLE001 - every step reports for itself
                steps[name], details[name] = "fail", f"{type(exc).__name__}: {exc}"
        return {"ok": not details, "steps": steps, "details": details, **self.facts}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--hostile", type=Path, required=True)
    parser.add_argument("--public", required=True)
    parser.add_argument("--near", required=True)
    parser.add_argument("--small", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get("SC_DISPOSABLE") != "1" or ctypes.windll.shell32.IsUserAnAdmin():
        print("refused: only as an ordinary user of a disposable hosted worker", file=sys.stderr)
        return 2
    app, saved = args.app.resolve(), {}
    work = Path(tempfile.mkdtemp(prefix="sc-hostile-"))
    try:
        for name in ("yt-dlp.exe", "qjs.exe"):
            if (app / name).exists():
                saved[name] = work / ("saved-" + name)
                shutil.move(app / name, saved[name])
            shutil.copyfile(args.hostile / "hostile.exe", app / name)
        shutil.copytree(args.hostile / "sc-hostile", app / "sc-hostile", dirs_exist_ok=True)
        try:
            report = Check(app, args.public, args.near, work, args.small).execute()
        except Exception as exc:  # noqa: BLE001
            report = {"ok": False, "details": {"start": f"{type(exc).__name__}: {exc}"}}
    finally:
        shutil.rmtree(app / "sc-hostile", ignore_errors=True)
        for name, path in saved.items():
            (app / name).unlink(missing_ok=True)
            shutil.move(path, app / name)
    text = json.dumps(report, indent=1, sort_keys=True)
    args.report.write_text(text, encoding="utf-8")
    print(text, flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    os._exit(main())
