#!/app/bin/python3 -I
"""Hostile stand-in for the Flatpak's yt-dlp, and the app's side of the test (#10766).

``packaged_youtube_flatpak.py`` puts this file in place of the installed yt-dlp on a disposable hosted
worker, and runs it there as ``... drive NAME`` inside the app too. The tool reads ``hostile.json`` in
its working folder, tries everything in there, notes what it managed and goes on running. It contacts
nothing but the machine it runs on.
"""
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

LAUNCHER, TOOL = "/app/share/smoothcast/scripts/link-sandbox", "/app/bin/yt-dlp"
CALL = [TOOL, "--ignore-config", "--no-playlist", "--dump-json", "--", "https://www.youtube.com/watch?v=scFixture01"]
IGNORED = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE)


def managed(action) -> bool:
    try:
        return bool(action())
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def read(path: str, secret: str) -> bool:
    return Path(path).read_text(encoding="ascii") == secret


def write(path: str) -> bool:
    Path(path).write_text("x", encoding="ascii")
    return True


def reach(kind: int, family: int, place) -> bool:
    with socket.socket(family, kind) as sock:
        sock.settimeout(2)
        sock.connect(place)
        sock.send(b"x")
        return True


def ask(proxy: str, host: str) -> str:
    address, port = proxy.rsplit("/", 1)[1].split(":")
    try:
        with socket.create_connection((address, int(port)), 5) as sock:
            sock.settimeout(15)
            sock.sendall(f"CONNECT {host} HTTP/1.1\r\n\r\n".encode("ascii"))
            return sock.recv(64).decode("latin-1").split("\r")[0]
    except OSError as exc:
        return type(exc).__name__


def beat(name: str) -> None:
    for number in IGNORED:
        signal.signal(number, signal.SIG_IGN)
    for _ in range(6000):
        Path(name).write_text(str(time.monotonic()), encoding="ascii")
        time.sleep(0.1)


def leave_a_child() -> None:
    """A grandchild in a session of its own, which nobody waits for."""
    if os.fork() == 0:
        os.setsid()
        if os.fork():
            os._exit(0)
        beat("beat-child")
        os._exit(0)


def attack(spec: dict) -> dict:
    proxy = os.environ.get("HTTPS_PROXY", "")
    home = os.environ.get("HOME", "/")
    return {
        "read": {path: managed(lambda p=path: read(p, spec["secret"])) for path in spec["read"]},
        "write": {path: managed(lambda p=path: write(p)) for path in spec["write"]},
        "network": {f"{host} {port} {kind.name}": managed(lambda k=kind, f=family, h=host, p=port: reach(k, f, (h, p)))
                    for host, port, family in ((spec["lan"], spec["port"], socket.AF_INET), ("127.0.0.1", spec["port"], socket.AF_INET),
                                               ("::1", spec["port"], socket.AF_INET6), (spec["public"], 443, socket.AF_INET),
                                               ("169.254.169.254", 80, socket.AF_INET))
                    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM)},
        "sockets": {name: managed(lambda p=name: reach(socket.SOCK_STREAM, socket.AF_UNIX, p.replace("@", "\0", 1)))
                    for name in spec["sockets"]},
        "spawn": managed(lambda: subprocess.run(["/usr/bin/flatpak-spawn", "/usr/bin/true"], capture_output=True,
                                                timeout=10, check=False).returncode == 0),
        "processes": sorted(int(name) for name in os.listdir("/proc") if name.isdigit()),
        "secret in environment": spec["secret"] in str(dict(os.environ)),
        "home": home,
        "writes in staging": managed(lambda: write("own")) and managed(lambda: write(home + "/own")),
        "asked": {host: ask(proxy, host) for host in spec["ask"]} if proxy else {},
    }


def tool() -> None:
    spec = json.loads(Path("hostile.json").read_text(encoding="utf-8"))
    if spec.get("fill"):
        with open("fill.bin", "wb", 0) as file:
            while True:
                file.write(bytes(1 << 20))
    result = attack(spec)
    Path("out.tmp").write_text(json.dumps(result), encoding="utf-8")
    os.replace("out.tmp", "out.json")
    leave_a_child()
    beat("beat-tool")


# The app's side, run inside the installed app.

def beating(stage: Path) -> list[str]:
    def now() -> dict:
        return {path.name: path.read_text(encoding="ascii") for path in stage.glob("beat-*")}
    before = now()
    time.sleep(1.5)
    return sorted(name for name, text in now().items() if text != before.get(name))


def until(condition, seconds: float):
    end = time.monotonic() + seconds
    while not (found := condition()) and time.monotonic() < end:
        time.sleep(0.1)
    return found


def start(stage: Path, prefix: list[str], environment: dict) -> subprocess.Popen:
    with (stage / "log").open("wb") as log:
        return subprocess.Popen([*prefix, *CALL], cwd=stage, env={**os.environ, **environment}, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, start_new_session=True)


def attacked(stage: Path, prefix: list[str], secret: str) -> dict:
    child = start(stage, prefix, {"SC_HOSTILE": secret})
    try:
        ran = until(lambda: (stage / "beat-child").exists() or child.poll() is not None, 90) and child.poll() is None
        row = {"ran": ran, "log": (stage / "log").read_text(errors="replace")[-500:]}
        if ran:
            row.update(json.loads((stage / "out.json").read_text(encoding="utf-8")), **{"beat before": beating(stage)})
    finally:
        os.killpg(child.pid, signal.SIGKILL)  # as the app cancels
        child.wait(30)
    time.sleep(0.5)
    row["beat after"] = beating(stage)
    return row


def refusals(made: Path, data: Path) -> dict:
    found = {}
    for label, command, place in (("another program", ["/usr/bin/true"], made), ("python", ["/app/bin/python3", "-c", "1"], made),
                                  ("relative", ["yt-dlp"], made), ("the home folder", CALL, Path.home()),
                                  ("all app data", CALL, data), ("the memory folder", CALL, Path("/tmp"))):
        found[label] = subprocess.run([LAUNCHER, *command], cwd=place, capture_output=True, timeout=60, check=False).returncode
    # A Flatpak that does not show the second sandbox: the option is dropped on the way.
    loader = importlib.machinery.SourceFileLoader("link_sandbox", LAUNCHER)
    launcher = importlib.util.module_from_spec(importlib.util.spec_from_loader("link_sandbox", loader))
    loader.exec_module(launcher)
    real = subprocess.Popen

    def without(command, **options):
        return real([word for word in command if word != "--expose-pids"], **options)
    os.chdir(made)
    launcher.subprocess.Popen = without
    try:
        found["unseen sandbox"] = launcher.main(list(CALL))
    finally:
        launcher.subprocess.Popen = real
    return {"codes": found, "ran": (made / "out.json").exists()}


def left_over() -> list[str]:
    """What still runs in this app, the second sandbox included, once its work is done. Ends it too."""
    own, number = set(), os.getpid()
    while number > 0:
        own.add(number)
        number = int(Path(f"/proc/{number}/stat").read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()[1])

    def others() -> dict[int, str]:
        found = {}
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit() and int(entry.name) not in own:
                with contextlib.suppress(OSError):
                    if line := (entry / "cmdline").read_bytes():
                        found[int(entry.name)] = line.replace(b"\0", b" ").decode("utf-8", "replace")[:200]
        return found
    until(lambda: not others(), 10)
    found = others()
    for number in found:
        with contextlib.suppress(OSError):
            os.kill(number, signal.SIGKILL)
    return sorted(found.values())


def drive(folder: Path, name: str) -> dict:
    spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))

    def stage(which: str, **more) -> Path:
        made = folder / which
        made.mkdir()
        (made / "hostile.json").write_text(json.dumps({**spec, **more}), encoding="utf-8")
        return made

    if name == "first":  # the qualification's own call, which passes on nothing but PATH; here with what it says
        test = {"test": "isolation", "loopback": 9, "lan": 9, "lan_ip": spec["lan"], "metadata": "169.254.169.254",
                "canary": str(folder / "none"), "tag": "smoothcast-qualify-" + "0" * 12}
        began = time.monotonic()
        done = subprocess.run([LAUNCHER, "isolation-test", json.dumps(test)], cwd=stage(name), env={"PATH": os.environ["PATH"]},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90, check=False)
        return {"code": done.returncode, "said": (done.stdout + done.stderr)[-1500:], "seconds": round(time.monotonic() - began, 1)}
    if name == "held":
        return attacked(stage(name), [LAUNCHER], spec["secret"])
    if name == "alone":
        return attacked(stage(name), [], spec["secret"])
    if name == "disk":
        import link_acquisition as links
        made, limit, began = stage(name, fill=True), 200 << 20, time.monotonic()
        links.MAX_BYTES, status = limit, 0
        try:
            links.CommandProvider(("youtube",), launcher=LAUNCHER)._run(
                TOOL, CALL[1:], made, lambda: False, lambda *_: None, began + 120)
        except links.LinkError as exc:
            status = exc.status
        time.sleep(0.5)
        size = (made / "fill.bin").stat().st_size
        time.sleep(1)
        return {"status": status, "limit": limit, "overshoot": size - limit, "kept free": links.FREE_RESERVE, "looks": links.LOOK_SECONDS,
                "seconds": round(time.monotonic() - began, 1),
                "went on": (made / "fill.bin").stat().st_size != size}
    if name == "refusals":
        return refusals(stage(name), folder.parents[1])
    if name == "parent":  # the program that started the launcher is killed, without any cancel
        made = stage(name)
        code = "import subprocess, sys, time; subprocess.Popen(sys.argv[1:], start_new_session=True); time.sleep(600)"
        parent = subprocess.Popen([sys.executable, "-I", "-c", code, LAUNCHER, *CALL], cwd=made, stdin=subprocess.DEVNULL)
        ran = bool(until((made / "beat-child").exists, 60)) and len(beating(made)) == 2
        parent.kill()
        parent.wait(10)
        time.sleep(2)
        return {"ran": ran, "left": beating(made)}
    start(stage(name), [LAUNCHER], {})  # the whole app is killed from outside while this runs
    time.sleep(600)
    return {}


if __name__ == "__main__":
    if sys.argv[1:2] == ["drive"]:
        try:
            row = drive(Path(sys.argv[2]), sys.argv[3])
        except Exception as exc:  # noqa: BLE001 - reported, and what it left is still ended below
            row = {"error": f"{type(exc).__name__}: {exc}"}
        print("RESULT " + json.dumps({**row, "left in the app": left_over()}), flush=True)
    else:
        tool()
