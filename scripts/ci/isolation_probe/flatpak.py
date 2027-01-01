#!/usr/bin/env python3
"""Hosted experiment (#10718): does flatpak-spawn --sandbox hold, and does its whole tree end?

Runs on a disposable hosted Linux machine with the published test bundle. Fixtures of its own only.
"""
import json, os, signal, socket, subprocess, sys, threading, time
from pathlib import Path

APP = "io.github.gmanldn.SmoothCast"
HOME = Path.home()
DATA = HOME / ".var/app" / APP
WORKER = r'''
import json, os, signal, socket, subprocess, sys, time
spec = json.loads(sys.argv[1]); out = {}
def attempt(action):
    try: return repr(action())[:200]
    except BaseException as exc: return "denied: " + type(exc).__name__ + " " + str(exc)[:80]
def reach(family, place):
    with socket.socket(family) as s: s.settimeout(2); s.connect(place); return "REACHED"
for path in spec["read"]: out["read " + path] = attempt(lambda: "READ " + open(path).read(20))
for path in spec["list"]: out["list " + path] = attempt(lambda: os.listdir(path))
for path in spec["write"]: out["write " + path] = attempt(lambda: ["WROTE", open(path, "w").close()])
for host in ("127.0.0.1", spec["lan"]): out["tcp " + host] = attempt(lambda: reach(socket.AF_INET, (host, spec["port"])))
out["dns"] = attempt(lambda: ["RESOLVED", socket.getaddrinfo("example.com", 443)[0][4]])
out["interfaces"] = attempt(lambda: [n for _, n in socket.if_nameindex()])
out["bus variables"] = {k: v for k, v in os.environ.items() if "BUS" in k or k in ("XDG_RUNTIME_DIR", "HOME", "DISPLAY", "WAYLAND_DISPLAY")}
for path in spec["buses"]: out["bus " + path] = attempt(lambda: reach(socket.AF_UNIX, path))
out["abstract session bus"] = attempt(lambda: reach(socket.AF_UNIX, spec["abstract"])) if spec.get("abstract") else None
out["flatpak-spawn again"] = attempt(lambda: (lambda r: [r.returncode, r.stdout + r.stderr[-120:]])(subprocess.run(["flatpak-spawn", "--host", "true"], capture_output=True, text=True, timeout=10)))
out["processes"] = attempt(lambda: sorted(int(p) for p in os.listdir("/proc") if p.isdigit()))
out["mount table names home"] = attempt(lambda: [l.split()[4] for l in open("/proc/self/mountinfo") if "/home" in l or "/run/user" in l])
if spec["fd"]:
    def ask():
        s = socket.socket(fileno=os.dup(spec["fd"])); s.settimeout(5); s.sendall(b"hello"); return s.recv(20)
    out["inherited socket"] = attempt(ask)
stage = spec["stage"]
open(stage + "/out.json", "w").write(json.dumps(out))
if os.fork() == 0:
    os.setsid()
    if os.fork(): os._exit(0)
    for n in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE): signal.signal(n, signal.SIG_IGN)
    for _ in range(900): open(stage + "/beat", "w").write(str(time.time())); time.sleep(0.1)
    os._exit(0)
for n in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE): signal.signal(n, signal.SIG_IGN)
for _ in range(900): open(stage + "/beat0", "w").write(str(time.time())); time.sleep(0.1)
'''
# The app: starts the worker as its own sandbox would, then waits to be told how to end it.
OWNER = r'''
import json, os, signal, socket, subprocess, sys, threading, time
spec = json.loads(sys.argv[1]); ours, theirs = socket.socketpair()
threading.Thread(target=lambda: ours.sendall(b"answer to " + ours.recv(20)), daemon=True).start()
os.makedirs(spec["stage"], exist_ok=True); spec["fd"] = theirs.fileno() if spec["forward"] else 0
command = ["flatpak-spawn", *spec["options"], *(["--forward-fd=%d" % theirs.fileno()] if spec["forward"] else []), "python3", "-I", "-c", spec["worker"], json.dumps(spec)]
log = open(spec["log"], "w")
child = subprocess.Popen(command, pass_fds=(theirs.fileno(),), stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
print("STARTED", flush=True)
def sandboxed():
    """What this app sees of the worker, when its process numbers are exposed."""
    found = []
    for name in os.listdir("/proc"):
        try:
            if name.isdigit() and spec["stage"].encode() in open(f"/proc/{name}/cmdline", "rb").read() and int(name) not in (os.getpid(), child.pid): found.append(int(name))
        except OSError: pass
    return found
time.sleep(2); print("SEEN", sandboxed(), flush=True)
sys.stdin.readline()
if spec["signal"] == "PORTAL":
    # The portal's own call: SIGKILL to the worker's whole process group, its first process included.
    import re
    pid = int(re.search(r"child_pid: (\d+)|pid (\d+)|(\d+)", open(spec["log"]).read() or "0")[0].split()[-1])
    print("SENT", pid, subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Flatpak", "--object-path", "/org/freedesktop/portal/Flatpak", "--method", "org.freedesktop.portal.Flatpak.SpawnSignal", str(pid), "9", "true"], capture_output=True, text=True), flush=True)
    sys.stdin.readline()
if spec["signal"] == "TREE":
    for _ in range(5):
        for pid in sandboxed(): os.kill(pid, signal.SIGKILL)
    print("SENT", flush=True); sys.stdin.readline()
os.killpg(child.pid, getattr(signal, spec["signal"])); print("SENT", child.wait(), flush=True)
sys.stdin.readline()
'''


def beating(path):
    try:
        first = path.read_text()
        time.sleep(0.8)
        return path.read_text() != first
    except OSError:
        return False


def main():
    facts = {"flatpak": subprocess.run(["flatpak", "--version"], capture_output=True, text=True).stdout.strip(),
             "bus": os.environ.get("DBUS_SESSION_BUS_ADDRESS")}
    videos = Path(subprocess.run(["xdg-user-dir", "VIDEOS"], capture_output=True, text=True).stdout.strip() or HOME / "Videos")
    facts["videos"] = str(videos)
    for folder in (videos, DATA / "data"):
        folder.mkdir(parents=True, exist_ok=True)
    files = [videos / "canary", DATA / "data/canary", HOME / "canary"]
    for path in files:
        path.write_text("CANARY")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect(("10.255.255.255", 1))
        lan = route.getsockname()[0]
    hits = []
    loop = socket.create_server(("127.0.0.1", 0))
    port = loop.getsockname()[1]
    def serve(name, server):
        while True:
            server.accept()[0].close()
            hits.append(name)
    for name, server in (("loopback", loop), ("lan", socket.create_server((lan, port)))):
        threading.Thread(target=serve, args=(name, server), daemon=True).start()
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    bus = facts["bus"] or ""
    base = {"read": list(map(str, files)), "list": [str(HOME), str(videos), str(DATA), "/run/host", runtime, "/run/flatpak", "/app"],
            "write": [str(DATA / "data/new"), str(videos / "new"), str(HOME / "new"), "/app/new"], "lan": lan, "port": port,
            "buses": [runtime + "/bus", "/run/flatpak/bus", "/run/dbus/system_bus_socket", *([bus.split("path=")[1].split(",")[0]] if "path=" in bus else [])],
            "abstract": "\0" + bus.split("abstract=")[1].split(",")[0] if "abstract=" in bus else "", "worker": WORKER, "forward": True}
    strict = ["--sandbox", "--no-network", "--clear-env", "--env=PATH=/app/bin:/usr/bin"]
    # How the worker may share one folder with the app, and how it is ended.
    rounds = [("control: no --sandbox", [], "cancel", "SIGKILL", "cache"),
              ("cancel by SIGKILL", [*strict], "cancel", "SIGKILL", "sandbox"),
              ("cancel by SIGKILL, watching the bus", [*strict, "--watch-bus"], "cancel", "SIGKILL", "sandbox"),
              ("cancel by SIGTERM", [*strict, "--watch-bus"], "cancel", "SIGTERM", "sandbox"),
              ("app killed", [*strict], "kill app", "SIGKILL", "sandbox"),
              ("app killed, watching the bus", [*strict, "--watch-bus"], "kill app", "SIGKILL", "sandbox"),
              ("flatpak kill, watching the bus", [*strict, "--watch-bus"], "flatpak kill", "SIGKILL", "sandbox"),
              ("cancel through the portal", [*strict, "--watch-bus", "-v"], "cancel", "PORTAL", "sandbox"),
              ("exposed: cancel by killing what the app sees", [*strict, "--watch-bus", "--expose-pids"], "cancel", "TREE", "sandbox"),
              ("exposed: cancel by SIGKILL of flatpak-spawn", [*strict, "--watch-bus", "--expose-pids"], "cancel", "SIGKILL", "sandbox"),
              ("exposed: app killed", [*strict, "--watch-bus", "--expose-pids"], "kill app", "SIGKILL", "sandbox"),
              ("exposed: flatpak kill", [*strict, "--watch-bus", "--expose-pids"], "flatpak kill", "SIGKILL", "sandbox"),
              ("network left on", ["--sandbox", "--watch-bus"], "cancel", "SIGKILL", "sandbox")]
    for number, (name, options, ending, number_of_signal, kind) in enumerate(rounds):
        stage = DATA / (f"sandbox/stage{number}" if kind == "sandbox" else f"cache/stage{number}")
        stage.mkdir(parents=True)
        log = DATA / f"cache/log{number}"
        log.parent.mkdir(exist_ok=True)
        if kind == "sandbox":
            options = [*options, f"--sandbox-expose=stage{number}"]
        spec = {**base, "options": options, "signal": number_of_signal, "stage": str(stage), "log": str(log)}
        hits.clear()
        app = subprocess.Popen(["flatpak", "run", "--command=python3", APP, "-c", OWNER, json.dumps(spec)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True)
        until = time.monotonic() + 40
        while not (stage / "beat").exists() and app.poll() is None and time.monotonic() < until:
            time.sleep(0.2)
        time.sleep(1)
        row = {"started": (stage / "out.json").exists(), "beating before": beating(stage / "beat"), "hits": sorted(set(hits))}
        if row["started"]:
            row["worker"] = json.loads((stage / "out.json").read_text())
            if number not in (0, 1, 9, len(rounds) - 1):
                row["worker"] = {k: v for k, v in row["worker"].items() if k in ("processes", "interfaces", "inherited socket")}
        if ending == "cancel":
            app.stdin.write("\n")
            app.stdin.flush()
        elif ending == "kill app":
            os.killpg(app.pid, signal.SIGKILL)
        else:
            row["flatpak kill"] = subprocess.run(["flatpak", "kill", APP], capture_output=True, text=True).stderr
        time.sleep(1)
        ended = time.monotonic()
        while (beating(stage / "beat") or beating(stage / "beat0")) and time.monotonic() - ended < 12:
            pass
        row["first process outlived it by 12 s"], row["re-sessioned child outlived it by 12 s"] = beating(stage / "beat0"), beating(stage / "beat")
        if app.poll() is not None:
            row["app said"] = app.stdout.read()[-500:]
        row["log"] = log.read_text()[-400:] if log.exists() else None
        facts[name] = row
        if app.poll() is None:
            os.killpg(app.pid, signal.SIGKILL)
            row["app said"] = app.stdout.read()[-500:]
        subprocess.run(["flatpak", "kill", APP], capture_output=True)
        subprocess.run(["pkill", "-9", "-f", str(stage)], capture_output=True)
        time.sleep(1)
    facts["new files"] = [p for p in base["write"] if os.path.exists(p)]
    help_text = subprocess.run(["flatpak", "run", "--command=flatpak-spawn", APP, "--help"], capture_output=True, text=True).stdout
    facts["spawn options"] = [line.strip() for line in help_text.splitlines() if "--" in line]
    print(json.dumps(facts, indent=1))


main()
