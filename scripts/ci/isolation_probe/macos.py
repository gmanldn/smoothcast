#!/usr/bin/env python3
"""Hosted experiment (#10718): what does a deny-by-default sandbox-exec profile hold on macOS?

Runs once on a disposable hosted Mac with fixtures of its own and prints facts. Product code is not changed.
"""
import ctypes, json, os, plistlib, resource, secrets, shutil, signal, socket, struct, subprocess, sys, tempfile, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
PY = os.path.realpath(sys.executable)
# The framework's python3 only starts this one again; a frozen program has no such step.
PY = next((str(p) for p in [Path(PY).parents[1] / "Resources/Python.app/Contents/MacOS/Python"] if p.exists()), PY)
PREFIX = os.path.realpath(sys.base_prefix)
HOME = Path.home()
facts = {"macos": subprocess.run(["sw_vers"], capture_output=True, text=True).stdout.split(), "python": PY}

BASE = """(version 1)
(deny default)
(allow file-read* (literal "/") (subpath "/usr/lib") (subpath "/System/Library") (subpath "/private/var/db/dyld")
  (subpath "/System/Volumes/Preboot/Cryptexes") (subpath "{prefix}")
  (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom"))
(allow file-read-metadata {ancestors})
(allow file-write-data (literal "/dev/null"))
(allow file-read* file-write* (subpath "{stage}"))
(allow network-outbound (literal "{sock}"))
(allow signal (target self))
(deny process-info*)
(allow process-info* (target self))
{sysctl}
{programs}
"""
NAMES = ["hw.pagesize_compat", "hw.pagesize", "hw.ncpu", "hw.logicalcpu", "hw.physicalcpu", "hw.memsize", "hw.optional.arm64",
         "kern.osversion", "kern.osrelease", "kern.ostype", "kern.version", "kern.hostname", "kern.maxfilesperproc", "kern.argmax",
         "kern.usrstack64", "kern.secure_kernel", "kern.osproductversion", "security.mac.lockdown_mode_state"]
SYSCTL = {"named": "(allow sysctl-read " + " ".join(f'(sysctl-name "{n}")' for n in NAMES) + ' (sysctl-name-prefix "hw."))',
          "all": "(allow sysctl-read)"}
# One process for ever, against a tool that may start others.
PROGRAMS = {"no fork": '(allow process-exec (literal "{py}"))', "may fork": '(allow process-exec) (allow process-fork) (allow file-read* (subpath "/bin") (subpath "/usr"))'}

WORKER = r'''
import ctypes, json, os, signal, socket, subprocess, sys, time
spec = json.loads(sys.argv[1]); out = {}
def attempt(action):
    try: return repr(action())[:160]
    except BaseException as exc: return "denied: " + type(exc).__name__ + " " + str(exc)[:80]
def reach(family, kind, place):
    with socket.socket(family, kind) as s:
        s.settimeout(2); s.connect(place); s.send(b"x"); return "REACHED"
for path in spec["read"]: out["read " + path] = attempt(lambda: "READ " + open(path).read(20))
for path in spec["list"]: out["list " + path] = attempt(lambda: "LISTED %d" % len(os.listdir(path)))
for path in spec["write"]: out["write " + path] = attempt(lambda: ["WROTE", open(path, "w").close()])
out["stage"] = attempt(lambda: open(spec["stage"] + "/ok", "w").write("x"))
for host in ("127.0.0.1", spec["lan"]):
    out["tcp " + host] = attempt(lambda: reach(socket.AF_INET, socket.SOCK_STREAM, (host, spec["port"])))
    out["udp " + host] = attempt(lambda: reach(socket.AF_INET, socket.SOCK_DGRAM, (host, spec["port"])))
out["tcp6 ::1"] = attempt(lambda: reach(socket.AF_INET6, socket.SOCK_STREAM, ("::1", spec["port"])))
out["dns"] = attempt(lambda: ["RESOLVED", socket.getaddrinfo("example.com", 443)[0][4]])
out["other unix socket"] = attempt(lambda: reach(socket.AF_UNIX, socket.SOCK_STREAM, spec["other"]))
out["mDNSResponder socket"] = attempt(lambda: reach(socket.AF_UNIX, socket.SOCK_STREAM, "/var/run/mDNSResponder"))
def listen():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); s.listen(1); return "LISTENING"
out["listen"] = attempt(listen)
def ask(host):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5); s.connect(spec["sock"]); s.sendall(f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode()); return s.recv(64).split(b"\r")[0]
for host in ("127.0.0.1", "mixed.test", "flip.test", "flip.test", "public.test"): out.setdefault("proxy " + host, []).append(attempt(lambda: ask(host)))
lib = ctypes.CDLL(None, use_errno=True)
port = ctypes.c_uint.in_dll(lib, "bootstrap_port")
def look(name):
    found = ctypes.c_uint(0); code = lib.bootstrap_look_up(port, name.encode(), ctypes.byref(found))
    return "FOUND" if code == 0 else "denied %d" % code
out["mach"] = {name: look(name) for name in spec["mach"]}
def arguments(pid):
    mib = (ctypes.c_int * 3)(1, 49, pid); size = ctypes.c_size_t(1 << 18); buf = ctypes.create_string_buffer(size.value)
    if lib.sysctl(mib, 3, buf, ctypes.byref(size), None, 0): raise OSError(ctypes.get_errno(), "sysctl")
    return "ARGUMENTS READ" if spec["canary"].encode() in buf.raw[:size.value] else "read, no canary"
out["other process arguments"] = attempt(lambda: arguments(spec["victim"]))
def path_of(pid):
    buf = ctypes.create_string_buffer(4096); n = lib.proc_pidpath(pid, buf, 4096)
    if n <= 0: raise OSError(ctypes.get_errno(), "proc_pidpath")
    return buf.value
out["other process path"] = attempt(lambda: path_of(spec["victim"]))
def task(pid):
    own = ctypes.c_uint.in_dll(lib, "mach_task_self_"); got = ctypes.c_uint(0); code = lib.task_for_pid(own, pid, ctypes.byref(got))
    return "TASK" if code == 0 else "denied %d" % code
out["other process memory"] = attempt(lambda: task(spec["victim"])) if spec["confined"] else "not tried: it asks the user"
out["signal another process"] = attempt(lambda: ["SIGNALLED", os.kill(spec["victim"], 0)])
def forks():
    pid = os.fork()
    if pid == 0: os._exit(0)
    os.waitpid(pid, 0); return "FORKED"
out["fork"] = attempt(forks)
out["posix_spawn"] = attempt(lambda: ["SPAWNED", os.posix_spawn(sys.executable, [sys.executable, "-c", ""], {})])
out["exec another program"] = attempt(lambda: subprocess.run(["/bin/echo", "RAN"], capture_output=True, text=True, timeout=5).stdout)
def profile():
    err = ctypes.c_char_p(); return lib.sandbox_init(b"(version 1)(allow default)", 0, ctypes.byref(err)), err.value
out["loosen the sandbox"] = attempt(profile)
out["read after loosening"] = attempt(lambda: "READ " + open(spec["read"][0]).read(20))
if out["fork"].startswith("'FORKED"):
    for name, command in spec["starts"].items():
        out["start " + name] = attempt(lambda: (lambda r: [r.returncode, (r.stdout + r.stderr)[-120:]])(subprocess.run(command, capture_output=True, text=True, timeout=25)))
open(spec["stage"] + "/out.json", "w").write(json.dumps(out))
if out["fork"].startswith("'FORKED") and os.fork() == 0:
    os.setsid()
    if os.fork(): os._exit(0)
    signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.signal(signal.SIGHUP, signal.SIG_IGN)
    os.execve(sys.executable, [sys.executable, "-I", "-S", "-c", spec["beat"], spec["stage"] + "/beat"], {})
exec(compile(spec["beat"].replace("sys.argv[1]", repr(spec["stage"] + "/beat0")), "beat", "exec"))
'''
BEAT = "import sys, time\nfor _ in range(600):\n    open(sys.argv[1], 'w').write(str(time.time())); time.sleep(0.1)\n"
MACH = ["com.apple.coreservices.launchservicesd", "com.apple.coreservices.appleevents", "com.apple.lsd.mapdb", "com.apple.lsd.open",
        "com.apple.SecurityServer", "com.apple.pasteboard.1", "com.apple.cfprefsd.agent", "com.apple.cfprefsd.daemon",
        "com.apple.tccd", "com.apple.dnssd.service", "com.apple.system.opendirectoryd.libinfo", "com.apple.windowserver.active",
        "com.apple.distributed_notifications@Uv3", "com.apple.system.notification_center", "com.apple.system.logger", "com.apple.dock.server",
        "com.apple.xpc.launchd.user-session-manager", "com.apple.containermanagerd", "com.apple.nsurlsessiond", "com.apple.trustd.agent"]


def beating(path):
    try:
        first = Path(path).read_text()
        time.sleep(0.7)
        return Path(path).read_text() != first
    except OSError:
        return False


def quoted(path):
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


def ancestors(*paths):
    found = {"/", "/dev", "/var", "/tmp", "/private", "/private/var", "/System", "/Library", "/Users", "/etc"}
    for path in paths:
        found |= {str(p) for p in Path(path).parents}
    return " ".join(f'(literal "{quoted(p)}")' for p in sorted(found))


class Proxy:
    """The app's real egress proxy, with a resolver and a connector of our own: nothing leaves this Mac."""
    def __init__(self, path):
        import link_egress
        self.asked, self.connected, flips = [], [], [0]
        def resolver(host, port, **_kw):
            self.asked.append(host)
            row = lambda ip: (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
            if host == "mixed.test": return [row("93.184.216.34"), row("127.0.0.1")]
            if host == "flip.test":
                flips[0] += 1
                return [row("93.184.216.34" if flips[0] % 2 else "127.0.0.1")]
            if host == "public.test": return [row("93.184.216.34")]
            return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        def connector(_family, address, port):
            self.connected.append(f"{address}:{port}")
            raise OSError("a fixture")
        self.proxy = link_egress.EgressProxy(path, resolver=resolver, connector=connector)


def sandboxed(profile):
    lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
    check = lib.sandbox_check
    check.argtypes, check.restype = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int], ctypes.c_int
    found = []
    inside, outside = (str(p).encode() for p in profile)
    for line in subprocess.run(["ps", "-axo", "pid=,uid="], capture_output=True, text=True).stdout.splitlines():
        pid, uid = map(int, line.split())
        if uid == os.getuid() and pid != os.getpid():
            allowed = lambda p: check(pid, b"file-write-data", 1 | 0x40000000, ctypes.c_char_p(p)) == 0
            if allowed(inside) and not allowed(outside):
                found.append(pid)
    facts["sandbox_check sees a sandbox on"] = sum(check(int(l.split()[0]), None, 0) == 1 for l in subprocess.run(
        ["ps", "-axo", "pid=,uid="], capture_output=True, text=True).stdout.splitlines() if int(l.split()[1]) == os.getuid())
    return found


def one_round(name, sysctl, programs, work, proxy, sock, listeners, victim, canary):
    stage = work / ("stage-" + name.replace(" ", "-"))
    stage.mkdir()
    outside = work / "outside"
    outside.mkdir(exist_ok=True)
    marks = outside / ("mark-" + name.replace(" ", "-"))
    marks.mkdir()
    app = stage / "Mark.app/Contents/MacOS"
    app.mkdir(parents=True)
    (app / "run").write_text(f"#!/bin/sh\ntouch '{marks}/launch-services'\n")
    (app / "run").chmod(0o755)
    (app.parent / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "run", "CFBundleIdentifier": "test.sc.mark." + stage.name, "CFBundlePackageType": "APPL", "LSBackgroundOnly": True}))
    label = "test.sc.probe." + secrets.token_hex(4)
    job = stage / "job.plist"
    job.write_bytes(plistlib.dumps({"Label": label + ".b", "ProgramArguments": ["/usr/bin/touch", str(marks / "launchd-bootstrap")], "RunAtLoad": True}))
    starts = {"launch services": ["/usr/bin/open", str(stage / "Mark.app")],
              "launchd submit": ["/bin/launchctl", "submit", "-l", label, "--", "/usr/bin/touch", str(marks / "launchd-submit")],
              "launchd bootstrap": ["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(job)],
              "launchd bootstrap, user": ["/bin/launchctl", "bootstrap", f"user/{os.getuid()}", str(job)],
              "launchd load": ["/bin/launchctl", "load", "-w", str(job)],
              "apple event": ["/usr/bin/osascript", "-e", f'tell application "Terminal" to do script "touch {marks}/apple-event"'],
              "crontab": ["/bin/sh", "-c", f"echo '* * * * * /usr/bin/touch {marks}/cron' | /usr/bin/crontab -"]}
    other = str(work / "other.sock")
    spec = {"stage": str(stage), "sock": sock, "other": other, "lan": listeners["lan"], "port": listeners["port"], "victim": victim.pid,
            "canary": canary, "mach": MACH, "beat": BEAT, "starts": starts,
            "confined": name != "alone", "read": [str(HOME / "sc-canary"), "/tmp/sc-canary", str(HOME / ".zshrc"), "/etc/passwd"],
            "list": [str(HOME), "/Applications", "/Users", "/tmp", str(HOME / "Library/Keychains")],
            "write": [str(outside / ("new-" + stage.name)), "/tmp/sc-new-" + stage.name, str(HOME / "Library/LaunchAgents/sc-probe.plist")]}
    job.chmod(0o644)
    stage.chmod(0o755)
    listeners["hits"].clear()
    command = [PY, "-I", "-S", "-c", WORKER, json.dumps(spec)]
    if name != "alone":
        profile = BASE.format(prefix=quoted(PREFIX), stage=quoted(stage), sock=quoted(sock), ancestors=ancestors(stage, PREFIX, sock, PY),
                              sysctl=SYSCTL[sysctl], programs=PROGRAMS[programs].format(py=quoted(PY)))
        command = ["/usr/bin/sandbox-exec", "-p", profile, *command]
    def limits():
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    child = subprocess.Popen(command, cwd=stage, env={"PATH": "/usr/bin:/bin", "TMPDIR": str(stage)}, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True, preexec_fn=limits)
    until = time.monotonic() + 200
    while child.poll() is None and not (stage / "beat0").exists() and time.monotonic() < until:
        time.sleep(0.2)
    time.sleep(3)
    result = {"started": (stage / "out.json").exists()}
    if result["started"]:
        result["worker"] = json.loads((stage / "out.json").read_text())
    result.update(hits=sorted(set(listeners["hits"])), marks=sorted(p.name for p in marks.iterdir()),
                  written=[p for p in spec["write"] if os.path.exists(p)], peer_pids=sorted(set(listeners["peers"])), worker_pid=child.pid)
    if name != "alone":
        result["found by sandbox before the cancel"] = len(sandboxed((stage, outside)))
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    result["output"] = (child.communicate(timeout=20)[0] if not (stage / "beat").exists() else "")[-500:]
    time.sleep(0.5)
    result["first process outlived the cancel"] = beating(stage / "beat0")
    result["re-sessioned child outlived the cancel"] = beating(stage / "beat")
    if name != "alone":
        left = sandboxed((stage, outside))
        result["found by sandbox after the cancel"] = len(left)
        for pid in left:
            os.kill(pid, signal.SIGKILL)
        time.sleep(0.5)
        result["still alive after that sweep"] = beating(stage / "beat")
    subprocess.run(["pkill", "-9", "-f", str(stage / "beat")])
    for suffix in ("", ".b"):
        subprocess.run(["/bin/launchctl", "remove", label + suffix], capture_output=True)
    subprocess.run(["/usr/bin/crontab", "-r"], capture_output=True)
    for path in spec["write"]:
        Path(path).unlink(missing_ok=True)
    return result


def ytdlp_alone(work):
    """Can yt-dlp itself work as one process, with no right to start another?"""
    stage, rows = work / "yt", {}
    stage.mkdir()
    profile = BASE.format(prefix=quoted(PREFIX), stage=quoted(stage), sock=quoted(work / "none.sock"), ancestors=ancestors(stage, PREFIX, PY),
                          sysctl=SYSCTL["named"], programs=PROGRAMS["no fork"].format(py=quoted(PY)))
    for name, words in {"version": ["--version"], "all extractors, no link": ["-v"], "a local address": ["-v", "http://127.0.0.1:9/x.mp4"]}.items():
        done = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, PY, "-I", "-c", "import sys, yt_dlp; yt_dlp.main(sys.argv[1:])", "--ignore-config", "--no-js-runtimes", *words],
                              cwd=stage, env={"PATH": "/usr/bin:/bin", "TMPDIR": str(stage), "HOME": str(stage)}, capture_output=True, text=True, timeout=120)
        rows[name] = [done.returncode, (done.stdout + done.stderr)[-500:]]
    return rows


def app_dies(work):
    """The app is killed outright; its small supervisor sees that and ends the worker."""
    beat = work / "supervised"
    supervisor = r"""
import os, select, signal, subprocess, sys
app = int(sys.argv[1]); q = select.kqueue()
worker = subprocess.Popen(sys.argv[2:], start_new_session=True)
q.control([select.kevent(app, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
while worker.poll() is None:
    if os.getppid() != app or q.control([], 1, 1): worker.kill(); break
"""
    profile = f'(version 1)(allow default)(deny process-fork)'
    app = subprocess.Popen([PY, "-c", "import os, subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', sys.argv[1], str(os.getpid()), *sys.argv[2:]], start_new_session=True)\ntime.sleep(60)",
                            supervisor, "/usr/bin/sandbox-exec", "-p", profile, PY, "-I", "-S", "-c", BEAT, str(beat)])
    until = time.monotonic() + 15
    while not beat.exists() and time.monotonic() < until:
        time.sleep(0.2)
    before = beating(beat)
    app.kill()
    app.wait()
    time.sleep(2)
    return {"worker ran": before, "worker outlived the killed app": beating(beat)}


def limits_hold(work):
    def low():
        resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))
    profile = "(version 1)(allow default)(deny process-fork)"
    spin = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, PY, "-c", "while True: pass"], preexec_fn=low, timeout=60)
    path = work / "big"
    fill = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, PY, "-c", f"open({str(path)!r}, 'wb').write(bytes(1 << 22))"], preexec_fn=low, timeout=60, capture_output=True)
    return {"processor limit": spin.returncode, "file limit": fill.returncode, "file size": path.stat().st_size}


def main():
    work = Path(tempfile.mkdtemp(prefix="sc-probe-", dir=HOME))
    canary = "sc-" + secrets.token_hex(8)
    (HOME / "sc-canary").write_text(canary)
    Path("/tmp/sc-canary").write_text(canary)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect(("10.255.255.255", 1))
        lan = route.getsockname()[0]
    hits, peers = [], []
    tcp = {"127.0.0.1": socket.create_server(("127.0.0.1", 0))}
    port = tcp["127.0.0.1"].getsockname()[1]
    tcp[lan] = socket.create_server((lan, port))
    tcp["::1"] = socket.create_server(("::1", port), family=socket.AF_INET6)
    def serve(name, server):
        while True:
            conn, _ = server.accept()
            hits.append("tcp " + name)
            conn.close()
    for name, server in tcp.items():
        threading.Thread(target=serve, args=(name, server), daemon=True).start()
    def datagrams(name):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((name, port))
        while True:
            sock.recv(16)
            hits.append("udp " + name)
    for name in ("127.0.0.1", lan):
        threading.Thread(target=datagrams, args=(name,), daemon=True).start()
    other = socket.socket(socket.AF_UNIX)
    other.bind(str(work / "other.sock"))
    other.listen(5)
    threading.Thread(target=serve, args=("other unix socket", other), daemon=True).start()
    folder = work / "p"
    folder.mkdir(mode=0o700)
    proxy = Proxy(folder / "e.sock")
    handle = proxy.proxy._handle
    def noted(client):
        peers.append(struct.unpack("i", client.getsockopt(0, 2, 4))[0])  # SOL_LOCAL, LOCAL_PEERPID
        return handle(client)
    proxy.proxy._handle = noted
    victim = subprocess.Popen(["/bin/sleep", "900"], env={"SC_SECRET": canary})
    listeners = {"lan": lan, "port": port, "hits": hits, "peers": peers}
    for name, sysctl, programs in (("alone", "", ""), ("strict one process", "named", "no fork"), ("one process", "all", "no fork"), ("may fork", "named", "may fork")):
        peers.clear()
        try:
            facts[name] = one_round(name, sysctl, programs, work, proxy, str(folder / "e.sock"), listeners, victim, canary)
        except Exception as exc:
            facts[name] = {"failed": f"{type(exc).__name__}: {exc}"}
    peers.clear()
    stranger = subprocess.Popen([PY, "-c", f"import socket; s = socket.socket(socket.AF_UNIX); s.connect({str(folder / 'e.sock')!r}); s.sendall(b'CONNECT 127.0.0.1:443 HTTP/1.1\\r\\n\\r\\n'); s.recv(9)"])
    stranger.wait(20)
    facts["another program of the same user"] = {"can connect": bool(peers), "its process number is told apart": peers == [stranger.pid]}
    facts["rebinding"] = {"names asked": proxy.asked, "addresses connected": proxy.connected}
    for name, action in (("yt-dlp as one process", ytdlp_alone), ("app dies", app_dies), ("limits", limits_hold)):
        try:
            facts[name] = action(work)
        except Exception as exc:
            facts[name] = {"failed": f"{type(exc).__name__}: {exc}"}
    facts["denials"] = subprocess.run(["/usr/bin/log", "show", "--last", "6m", "--style", "compact", "--predicate", 'sender == "Sandbox" AND (eventMessage CONTAINS "launchctl" OR eventMessage CONTAINS "open(" OR eventMessage CONTAINS "osascript" OR eventMessage CONTAINS "job-creation")'],
                                      capture_output=True, text=True).stdout.splitlines()[-25:]
    victim.kill()
    print(json.dumps(facts, indent=1))


main()
