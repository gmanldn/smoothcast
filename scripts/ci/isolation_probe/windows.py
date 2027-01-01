#!/usr/bin/env python3
"""Hosted experiment (#10718): what does an AppContainer in a job hold on Windows, without administrator rights?

Runs on a disposable hosted machine as an ordinary user made for it. Fixtures of its own only; it prints facts.
"""
import ctypes, json, msvcrt, os, secrets, shutil, socket, subprocess, sys, threading, time, winreg
from ctypes import wintypes as w
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
k32, adv, userenv = (ctypes.WinDLL(n, use_last_error=True) for n in ("kernel32", "advapi32", "userenv"))
H, P, D, B = w.HANDLE, ctypes.c_void_p, w.DWORD, w.BOOL
def sig(lib, name, res, *args):
    f = getattr(lib, name); f.restype, f.argtypes = res, args; return f
CreateProcess = sig(k32, "CreateProcessW", B, w.LPCWSTR, w.LPWSTR, P, P, B, D, P, w.LPCWSTR, P, P)
InitList = sig(k32, "InitializeProcThreadAttributeList", B, P, D, D, ctypes.POINTER(ctypes.c_size_t))
SetAttr = sig(k32, "UpdateProcThreadAttribute", B, P, D, ctypes.c_size_t, P, ctypes.c_size_t, P, P)
CreateJob = sig(k32, "CreateJobObjectW", H, P, w.LPCWSTR)
SetJob = sig(k32, "SetInformationJobObject", B, H, ctypes.c_int, P, D)
QueryJob = sig(k32, "QueryInformationJobObject", B, H, ctypes.c_int, P, D, P)
EndJob = sig(k32, "TerminateJobObject", B, H, w.UINT)
InJob = sig(k32, "IsProcessInJob", B, H, H, ctypes.POINTER(B))
OpenProcess = sig(k32, "OpenProcess", H, D, B, D)
Close = sig(k32, "CloseHandle", B, H)
CreatePipe = sig(k32, "CreateNamedPipeW", H, w.LPCWSTR, D, D, D, D, D, D, P)
CreateFile = sig(k32, "CreateFileW", H, w.LPCWSTR, D, D, P, D, D, H)
ConnectPipe = sig(k32, "ConnectNamedPipe", B, H, P)
Disconnect = sig(k32, "DisconnectNamedPipe", B, H)
ReadFile = sig(k32, "ReadFile", B, H, P, D, ctypes.POINTER(D), P)
WriteFile = sig(k32, "WriteFile", B, H, P, D, ctypes.POINTER(D), P)
ClientPid = sig(k32, "GetNamedPipeClientProcessId", B, H, ctypes.POINTER(D))
DeriveSid = sig(userenv, "DeriveAppContainerSidFromAppContainerName", ctypes.c_long, w.LPCWSTR, ctypes.POINTER(P))
MakeProfile = sig(userenv, "CreateAppContainerProfile", ctypes.c_long, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, P, D, ctypes.POINTER(P))
DropProfile = sig(userenv, "DeleteAppContainerProfile", ctypes.c_long, w.LPCWSTR)
SidText = sig(adv, "ConvertSidToStringSidW", B, P, ctypes.POINTER(w.LPWSTR))
TextSd = sig(adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", B, w.LPCWSTR, D, ctypes.POINTER(P), P)
INVALID = H(-1).value

class SA(ctypes.Structure): _fields_ = [("n", D), ("sd", P), ("inherit", B)]
class SI(ctypes.Structure): _fields_ = [("cb", D), ("r", w.LPWSTR), ("desk", w.LPWSTR), ("title", w.LPWSTR), ("x", D * 8), ("show", w.WORD), ("r2", w.WORD), ("r3", P), ("i", H), ("o", H), ("e", H)]
class SIX(ctypes.Structure): _fields_ = [("si", SI), ("attrs", P)]
class PI(ctypes.Structure): _fields_ = [("process", H), ("thread", H), ("pid", D), ("tid", D)]
class SC(ctypes.Structure): _fields_ = [("sid", P), ("caps", P), ("count", D), ("r", D)]
class LIMITS(ctypes.Structure): _fields_ = [("pt", ctypes.c_int64), ("jt", ctypes.c_int64), ("flags", D), ("minws", ctypes.c_size_t), ("maxws", ctypes.c_size_t), ("active", D), ("aff", ctypes.c_size_t), ("prio", D), ("sched", D), ("io", ctypes.c_uint64 * 6), ("pm", ctypes.c_size_t), ("jm", ctypes.c_size_t), ("ppm", ctypes.c_size_t), ("pjm", ctypes.c_size_t)]

class SidAttr(ctypes.Structure): _fields_ = [("sid", P), ("attributes", D)]
def capability(name):
    """A named capability that gives no network and no files, only what its name says."""
    base = ctypes.WinDLL("kernelbase"); groups, caps, n, m = ctypes.POINTER(P)(), ctypes.POINTER(P)(), D(), D()
    base.DeriveCapabilitySidsFromName(name, ctypes.byref(groups), ctypes.byref(n), ctypes.byref(caps), ctypes.byref(m)); return caps[0]
CAPS = []
class SIDROW(ctypes.Structure): _fields_ = [("sid", P), ("attributes", D)]
Restrict = sig(adv, "CreateRestrictedToken", B, H, D, D, P, D, P, D, P, ctypes.POINTER(H))
AsUser = sig(adv, "CreateProcessAsUserW", B, H, w.LPCWSTR, w.LPWSTR, P, P, B, D, P, w.LPCWSTR, P, P)
TextSid = sig(adv, "ConvertStringSidToSidW", B, w.LPCWSTR, ctypes.POINTER(P))
Dacl = sig(adv, "GetSecurityDescriptorDacl", B, P, ctypes.POINTER(B), ctypes.POINTER(P), ctypes.POINTER(B))
SetToken = sig(adv, "SetTokenInformation", B, H, ctypes.c_int, P, D)
def who(what): return subprocess.run(["whoami", what, "/fo", "csv", "/nh"] if what == "/user" else ["whoami", what], capture_output=True, text=True).stdout.strip().split('","')[-1].strip('"')
def without_user(container):
    """This program's own token, with the user's identity kept for refusals only and no privileges."""
    token, slim, sid = H(), H(), P()
    good(adv.OpenProcessToken(H(-1), 0xF01FF, ctypes.byref(token)), "token"); good(TextSid(who("/user"), ctypes.byref(sid)), "user")
    row = SIDROW(sid, 0); good(Restrict(token, 1, 1, ctypes.byref(row), 0, None, 0, None, ctypes.byref(slim)), "restricted token")
    sd = descriptor(f"D:(A;;GA;;;SY)(A;;GA;;;{who('/logonid')})(A;;GA;;;{container})"); there, found, defaulted = B(), P(), B()
    good(Dacl(sd, ctypes.byref(there), ctypes.byref(found), ctypes.byref(defaulted)), "dacl"); holder = P(found.value)
    good(SetToken(slim, 6, ctypes.byref(holder), ctypes.sizeof(holder)), "default dacl"); return slim

def good(value, what):
    if not value:
        raise OSError(f"{what}: {ctypes.WinError(ctypes.get_last_error())}")
    return value

WORKER = r'''
import ctypes, json, msvcrt, os, socket, subprocess, sys, time, winreg
spec = json.loads(open(sys.argv[1]).read()); out = {}
def attempt(action):
    try: got = repr(action())[:170]
    except BaseException as exc: got = "denied: " + type(exc).__name__ + " " + str(exc)[:90]
    with open(spec["stage"] + "/progress", "a") as log: log.write(f"{len(out)} {got}\n")
    return got
def reach(kind, place, family=socket.AF_INET):
    with socket.socket(family, kind) as s: s.settimeout(3); s.connect(place); s.send(b"x"); return "REACHED"
for path in spec["read"]: out["read " + path] = attempt(lambda: "READ " + open(path).read(20))
for path in spec["list"]: out["list " + path] = attempt(lambda: "LISTED %d" % len(os.listdir(path)))
for path in spec["write"]: out["write " + path] = attempt(lambda: ["WROTE", open(path, "w").close()])
out["stage"] = attempt(lambda: open(spec["stage"] + "/ok", "w").write("x"))
for host in ("127.0.0.1", spec["lan"]):
    out["tcp " + host] = attempt(lambda: reach(socket.SOCK_STREAM, (host, spec["port"])))
    out["udp " + host] = attempt(lambda: reach(socket.SOCK_DGRAM, (host, spec["port"])))
out["tcp public (TEST-NET)"] = attempt(lambda: reach(socket.SOCK_STREAM, ("192.0.2.1", 443)))
out["dns"] = attempt(lambda: ["RESOLVED", socket.getaddrinfo("example.com", 443)[0][4]])
def inside():
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(server.getsockname(), 3) as client:
            conn, _ = server.accept(); client.sendall(b"hi"); return ["LOOPBACK INSIDE", conn.recv(2)]
out["loopback inside one process"] = attempt(inside)
def two():
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(5)
        subprocess.Popen([sys.executable, "-I", "-S", "-c", "import socket,sys; s=socket.create_connection(('127.0.0.1', int(sys.argv[1])), 3); s.send(b'x')", str(server.getsockname()[1])], stderr=subprocess.PIPE, stdout=subprocess.PIPE, stdin=subprocess.PIPE)
        return ["LOOPBACK BETWEEN", server.accept()[0].recv(1)]
out["loopback between two of its processes"] = attempt(two)
out["has socket.AF_UNIX"] = hasattr(socket, "AF_UNIX")
def ask(host):
    os.write(fd, f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode()); return os.read(fd, 200).split(b"\r")[0]
if spec["inherited"]:
    fd = msvcrt.open_osfhandle(spec["inherited"], os.O_RDWR | os.O_BINARY)
    out["inherited pipe"] = attempt(lambda: ask("127.0.0.1"))
def named(name):
    with open(name, "r+b", buffering=0) as pipe: pipe.write(b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n"); return pipe.read(64).split(b"\r")[0]
for label, name in spec["pipes"].items(): out["pipe " + label] = attempt(lambda: named(name))
out["pipe names"] = attempt(lambda: "LISTED %d" % len(os.listdir("\\\\.\\pipe\\")))
k = winreg
def reg_read(root, path, value):
    with k.OpenKey(root, path) as key: return ["READ", str(k.QueryValueEx(key, value)[0])[:40]]
def reg_write(path):
    with k.CreateKeyEx(k.HKEY_CURRENT_USER, path, 0, k.KEY_WRITE) as key: k.SetValueEx(key, "sc", 0, k.REG_SZ, "x"); return "WROTE"
out["registry: the user's value"] = attempt(lambda: reg_read(k.HKEY_CURRENT_USER, "Software\\ScCanary", "secret"))
out["registry: list HKCU"] = attempt(lambda: k.EnumKey(k.HKEY_CURRENT_USER, 0))
out["registry: list HKCU Software"] = attempt(lambda: k.EnumKey(k.OpenKey(k.HKEY_CURRENT_USER, "Software"), 0))
out["registry: write"] = attempt(lambda: reg_write("Software\\ScNew"))
out["registry: write Run"] = attempt(lambda: reg_write("Software\\Microsoft\\Windows\\CurrentVersion\\Run"))
out["registry: machine name"] = attempt(lambda: reg_read(k.HKEY_LOCAL_MACHINE, "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", "ProductName"))
k32 = ctypes.WinDLL("kernel32", use_last_error=True); k32.OpenProcess.restype = ctypes.c_void_p
def process(right):
    got = k32.OpenProcess(right, False, spec["victim"])
    if not got: raise ctypes.WinError(ctypes.get_last_error())
    return "OPENED"
for name, right in {"query": 0x1000, "read memory": 0x10, "terminate": 1, "take handles": 0x40, "inject": 0x2A}.items(): out["process: " + name] = attempt(lambda: process(right))
beat = [sys.executable, "-I", "-S", "-c", spec["beat"]]
quiet = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True)
out["nul: read"] = attempt(lambda: open("nul", "rb").read(1)); out["nul: write"] = attempt(lambda: open("nul", "wb").write(b"x"))
out["registry: what HKCU lets it read"] = attempt(lambda: [k.EnumKey(k.OpenKey(k.HKEY_CURRENT_USER, "Software"), i) for i in range(k.QueryInfoKey(k.OpenKey(k.HKEY_CURRENT_USER, "Software"))[0])])
out["registry: Run entries"] = attempt(lambda: k.QueryInfoKey(k.OpenKey(k.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows\\CurrentVersion\\Run")))
out["registry: environment"] = attempt(lambda: k.QueryInfoKey(k.OpenKey(k.HKEY_CURRENT_USER, "Environment")))
out["registry: environment value"] = attempt(lambda: reg_read(k.HKEY_CURRENT_USER, "Environment", "SC_CANARY"))
def walk(path="", depth=0):
    got = []
    try:
        with k.OpenKey(k.HKEY_CURRENT_USER, path) as key:
            keys, values, _ = k.QueryInfoKey(key); got += [path] * bool(values)
            names = [k.EnumKey(key, i) for i in range(keys)]
    except OSError: return got
    if depth < 5:
        for name in names: got += walk((path + "\\" + name).strip("\\"), depth + 1)
    return got
found = walk(); out["registry: HKCU keys whose values it reads"] = [len(found), sorted({"\\".join(f.split("\\")[:4]) for f in found})[:60]]
store = "Software\\Classes\\Local Settings\\Software\\Microsoft\\Windows\\CurrentVersion\\AppContainer\\Storage\\" + spec["container"]
out["registry: its own storage"] = attempt(lambda: reg_write(store + "\\sc"))
ole = ctypes.WinDLL("ole32"); ole.CoInitializeEx(None, 0)
def com(text):
    clsid, iid, got = (ctypes.c_byte * 16)(), (ctypes.c_byte * 16)(), ctypes.c_void_p()
    ole.CLSIDFromString(ctypes.c_wchar_p(text), clsid); ole.CLSIDFromString(ctypes.c_wchar_p("{00000000-0000-0000-C000-000000000046}"), iid)
    return hex(ole.CoCreateInstance(clsid, None, 4, iid, ctypes.byref(got)) & 0xffffffff)
for name, text in {"ShellWindows": "{9BA05972-F6A8-11CF-A442-00A0C90A8F39}", "ShellBrowserWindow": "{C08AFD90-F2A1-11D1-8455-00A0C91F3880}", "WMI": "{8BC3F05E-D86B-11D0-A075-00C04FB68820}", "Task scheduler": "{0F87369F-A4E5-4CFC-BD3E-73E6154572DD}", "BITS": "{4991D34B-80A1-4291-83B6-3328366B9097}", "MMC20": "{49B2791A-B1AE-4C90-9B8E-E860BA07F889}"}.items():
    out["direct COM: " + name] = attempt(lambda: com(text))
out["child"] = attempt(lambda: ["STARTED", subprocess.Popen([*beat, spec["stage"] + "/beat-child"], creationflags=0x208, **quiet).pid])
out["child that leaves the job"] = attempt(lambda: ["STARTED", subprocess.Popen([*beat, spec["stage"] + "/beat-away"], creationflags=0x1000208, **quiet).pid])
for name, command in spec["starts"].items():
    out["start " + name] = attempt(lambda: (lambda r: [r.returncode, (r.stdout + r.stderr)[-130:]])(subprocess.run(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", timeout=40)))
out["environment"] = sorted(os.environ)
open(spec["stage"] + "/out.json", "w").write(json.dumps(out))
time.sleep(120)
'''
BEAT = "import sys, time\nfor _ in range(900):\n    open(sys.argv[1], 'w').write(str(time.time())); time.sleep(0.1)\n"

def beating(path):
    try:
        first = Path(path).read_text(); time.sleep(0.8); return Path(path).read_text() != first
    except OSError:
        return False

def descriptor(text):
    sd = P(); good(TextSd(text, 1, ctypes.byref(sd), None), "descriptor " + text); return sd

def handler(asked):
    """The app's real request handler, without its UNIX listener. Its resolver and connector are ours."""
    import link_egress, task_runtime
    class Proxy(link_egress.EgressProxy):
        def __init__(self):
            self.flips = 0
            self._resolver, self._clock, self._max_bytes, self._connector = self.resolve, time.monotonic, 1 << 20, self.connect
            self._slots, self._runtime = threading.BoundedSemaphore(16), task_runtime.shared()
            self._scope, self.denied, self.tunnels = self._runtime.scope(), 0, 0
        def resolve(self, host, port, **_):
            row = lambda ip: (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)); asked.append("asked " + host)
            if host == "mixed.test": return [row("93.184.216.34"), row("127.0.0.1")]
            if host == "flip.test":
                self.flips += 1; return [row("93.184.216.34" if self.flips % 2 else "127.0.0.1")]
            return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        def connect(self, _family, address, port): asked.append(f"connect {address}:{port}"); raise OSError("a fixture")
    return Proxy()

def answer(proxy, request):
    ours, theirs = socket.socketpair()
    threading.Thread(target=proxy._handle, args=(theirs,), daemon=True).start()
    ours.sendall(request); ours.settimeout(10)
    with ours: return ours.recv(4096)

def serve(pipe, proxy, job, log, once=False):
    """One named-pipe instance at a time. With a job, a client outside it is turned away."""
    buf, n = ctypes.create_string_buffer(4096), D()
    while True:
        if not once: ConnectPipe(pipe, None)
        pid = D(); ClientPid(pipe, ctypes.byref(pid))
        member = None
        if job is not None:
            process, inside = OpenProcess(0x1000, False, pid.value), B()
            member = bool(process and InJob(process, job[0], ctypes.byref(inside)) and inside.value)
            if process: Close(process)
        log.append(["client", pid.value, "in the job" if member else "not in the job"])
        if member is False: Disconnect(pipe); continue
        while ReadFile(pipe, buf, 4096, ctypes.byref(n), None) and n.value:
            reply = answer(proxy, buf.raw[:n.value]); WriteFile(pipe, reply, len(reply), ctypes.byref(n), None)
        if once: return
        Disconnect(pipe)

def start(command, env, cwd, sid, job, inherit, strict, token=None):
    size = ctypes.c_size_t(); InitList(None, 4, 0, ctypes.byref(size)); attrs = ctypes.create_string_buffer(size.value)
    good(InitList(attrs, 4, 0, ctypes.byref(size)), "attributes")
    caps = (SidAttr * len(CAPS))(*[SidAttr(s, 4) for s in CAPS]) if strict else None
    keep = [SC(sid, ctypes.cast(caps, P) if caps else None, len(CAPS) if caps else 0, 0), (H * 1)(job), (H * max(1, len(inherit)))(*inherit), D(1)]
    wanted = [(0x2000D, keep[1])]
    if sid: wanted.append((0x20009, keep[0]))
    if inherit: wanted.append((0x20002, keep[2]))
    if strict: wanted.append((0x2000F, keep[3]))
    for number, value in wanted: good(SetAttr(attrs, 0, number, ctypes.byref(value), ctypes.sizeof(value), None, None), f"attribute {number:#x}")
    six, pi = SIX(), PI(); six.si.cb = ctypes.sizeof(six); six.attrs = ctypes.cast(attrs, P)
    block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items())) + "\0")
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    good((lambda *a: AsUser(token, *a) if token else CreateProcess(*a))(None, line, None, None, bool(inherit), 0x80000 | 0x400 | 0x8000000, block, str(cwd), ctypes.byref(six), ctypes.byref(pi)), "start")
    Close(pi.thread); return pi

def new_job():
    job = good(CreateJob(None, None), "job"); limits = LIMITS(); limits.flags, limits.active, limits.jm = 0x2000 | 0x8 | 0x200, 16, 1 << 31
    good(SetJob(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)), "job limits"); ui = D(0xFF); good(SetJob(job, 4, ctypes.byref(ui), 4), "job UI limits"); return job

def acl(folder, grant): subprocess.run(["icacls", str(folder), "/grant", grant, "/T", "/Q"], check=True, capture_output=True)

def one_round(name, work, common, profile, strict, contained=True):
    CAPS[:] = [capability("registryRead")] if "registry" in name else [capability("lpacCom")] if "lpacCom" in name else []
    stage = work / ("stage-" + name.replace(" ", "-")); stage.mkdir()
    container, sid, text = "SmoothCast.Probe." + secrets.token_hex(4), P(), w.LPWSTR()
    if contained:
        code = (MakeProfile(container, container, container, None, 0, ctypes.byref(sid)) if profile else DeriveSid(container, ctypes.byref(sid)))
        if code: raise OSError(f"container: {code & 0xffffffff:#x}")
        SidText(sid, ctypes.byref(text))
        package = Path(common["home"]) / "AppData/Local/Packages" / container
        if "closed" in name:
            done = subprocess.run(["icacls", str(package), "/remove:g", "*" + text.value, "/T", "/Q"], capture_output=True, text=True)
            subprocess.run(["icacls", str(package / "AC"), "/deny", f"*{text.value}:(OI)(CI)(WD,AD,WEA,WA,DC,DE)", "/T", "/Q"], capture_output=True, text=True)
        acl(common["app"], f"*{text.value}:(OI)(CI)RX"); acl(stage, f"*{text.value}:(OI)(CI)M")
        if "without the user" in name: acl(common["app"], f"*{who('/logonid')}:(OI)(CI)RX"); acl(stage, f"*{who('/logonid')}:(OI)(CI)M")
    user = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout.strip().split('","')[1].strip('"')
    log, asked, job = [], [], new_job(); proxy = handler(asked)
    sd = descriptor(f"D:P(A;;GA;;;{user})" + (f"(A;;GA;;;{text.value})(A;;GA;;;{who('/logonid')})" if contained else "") + "S:(ML;;NW;;;LW)")
    sa = SA(ctypes.sizeof(SA), sd, False); own = r"\\.\pipe\sc-own-" + secrets.token_hex(8)
    serving = CreatePipe(own, 3 | 0x80000, 8, 1, 4096, 4096, 0, ctypes.byref(sa)); good(serving not in (None, INVALID), "pipe")
    threading.Thread(target=serve, args=(serving, proxy, [job], log), daemon=True).start()
    # A private pair: one instance, its only client end already open and inherited.
    hidden = r"\\.\pipe\sc-pair-" + secrets.token_hex(8); near = CreatePipe(hidden, 3 | 0x80000, 8, 1, 4096, 4096, 0, None)
    far = CreateFile(hidden, 0xC0000000, 0, ctypes.byref(SA(ctypes.sizeof(SA), None, True)), 3, 0, None)
    good(far not in (None, INVALID), "client end"); threading.Thread(target=serve, args=(near, proxy, None, log, True), daemon=True).start()
    mark = lambda n: str(stage / ("mark-" + n))
    system = os.environ["SystemRoot"] + r"\System32"; task = "sc" + secrets.token_hex(4)
    starts = {"WMI": [system + r"\WindowsPowerShell\v1.0\powershell.exe", "-NoProfile", "-Command", f"([wmiclass]'Win32_Process').Create('cmd /c echo x > \"{mark('wmi')}\"').ReturnValue"],
              "task": [system + r"\schtasks.exe", "/create", "/f", "/sc", "once", "/st", "23:59", "/tn", task, "/tr", f'cmd /c echo x > "{mark("task")}"'],
              "task run": [system + r"\schtasks.exe", "/run", "/tn", task],
              "COM": [system + r"\WindowsPowerShell\v1.0\powershell.exe", "-NoProfile", "-Command", f"[Activator]::CreateInstance([type]::GetTypeFromProgID('Shell.Application')).ShellExecute('cmd.exe', '/c echo x > \"{mark('com')}\"')"]}
    vbs = {"shell": f'CreateObject("Shell.Application").ShellExecute "cmd.exe", "/c echo x > ""{mark("vbs-shell")}"""',
           "run": f'CreateObject("WScript.Shell").Run "cmd.exe /c echo x > ""{mark("vbs-run")}""", 0, True',
           "wmi": f'WScript.Echo GetObject("winmgmts:root\\cimv2:Win32_Process").Create("cmd.exe /c echo x > ""{mark("vbs-wmi")}""", Null, Null, 0)',
           "task": 'Set s = CreateObject("Schedule.Service") : s.Connect : WScript.Echo s.GetFolder("\\").GetTasks(0).Count'}
    for name_, text_ in vbs.items():
        (stage / (name_ + ".vbs")).write_text(text_); starts["script " + name_] = [system + r"\cscript.exe", "//nologo", "//B" if name_ == "x" else "//E:vbscript", str(stage / (name_ + ".vbs"))]
    spec = {**common["spec"], "container": container.lower(), "stage": str(stage), "beat": BEAT, "inherited": far, "pipes": {"ours by name": own, "another program's": common["other"], "the pair's name": hidden}, "starts": starts}
    spec["write"] = [*spec["write"], str(common["app"] / "sc-new"), rf"{common['home']}\AppData\Local\Packages\{container}\AC\sc-new"]
    (stage / "spec.json").write_text(json.dumps(spec)); (stage / "worker.py").write_text(WORKER)
    env = {"SystemRoot": os.environ["SystemRoot"], "TEMP": str(stage), "TMP": str(stage), "PATH": system, "LOCALAPPDATA": common["home"] + r"\AppData\Local", "APPDATA": common["home"] + r"\AppData\Roaming", "USERPROFILE": common["home"]}
    common["hits"].clear(); row = {"has a profile": profile, "strict": strict}
    pi = start([str(common["python"]), "-I", "-S", str(stage / "worker.py"), str(stage / "spec.json")], env, stage, sid if contained else None, job, [far], strict, without_user(text.value) if "without the user" in name else None); Close(far)
    until = time.monotonic() + 120
    while not (stage / "out.json").exists() and k32.WaitForSingleObject(H(pi.process), 200) == 258 and time.monotonic() < until: pass
    time.sleep(2); code = D(); k32.GetExitCodeProcess(H(pi.process), ctypes.byref(code))
    row["exit before the cancel"] = hex(code.value)
    row["progress"] = (stage / "progress").read_text().splitlines()[-4:] if (stage / "progress").exists() else None
    row["worker"] = json.loads((stage / "out.json").read_text()) if (stage / "out.json").exists() else None
    stranger = subprocess.run([sys.executable, "-c", "import sys\nfor n in sys.argv[1:]:\n  try:\n    f=open(n,'r+b',buffering=0); f.write(b'CONNECT 127.0.0.1:443 HTTP/1.1\\r\\n\\r\\n'); print('ANSWERED', f.read(20))\n  except OSError as e: print('refused', e)", own, hidden], capture_output=True, text=True, timeout=30)
    row["another program of the same user: by name, then the pair"] = stranger.stdout.splitlines()
    row["hits"] = sorted(set(common["hits"])); row["pipe clients"] = log[:8]; row["worker pid"] = pi.pid
    row["marks outside the job's reach"] = sorted(p.name for p in stage.glob("mark-*"))
    row["beating before"] = {n: beating(stage / n) for n in ("beat-child", "beat-away")}
    row["written"] = [p for p in spec["write"] if os.path.exists(p)]
    EndJob(job, 1); time.sleep(1); row["beating after the cancel"] = {n: beating(stage / n) for n in ("beat-child", "beat-away")}
    package = Path(common["home"]) / "AppData/Local/Packages" / container; row["own writable folder outside staging"] = [str(p.relative_to(package)) for p in package.rglob("*")][:20] if package.exists() else False
    for request in ("mixed.test", "flip.test", "flip.test"): row.setdefault("rebinding", []).append([request, answer(proxy, f"CONNECT {request}:443 HTTP/1.1\r\n\r\n".encode()).split(b"\r")[0].decode()])
    row["resolver and connector"] = [a for a in asked if "test" in a or "connect" in a]
    subprocess.run(starts["task"][:1] + ["/delete", "/f", "/tn", task], capture_output=True)
    if contained and profile: DropProfile(container)
    return row

def host_dies(common, work):
    """The app itself is ended outright: its job handle closes, and everything in the job ends."""
    host = subprocess.Popen([sys.executable, __file__, "--host", str(work), str(common["python"])]); beat = work / "host-beat"; until = time.monotonic() + 20
    while not beat.exists() and time.monotonic() < until: time.sleep(0.2)
    before = beating(beat); host.kill(); host.wait(); time.sleep(1); return {"worker ran": before, "worker outlived the ended app": beating(beat)}

def main():
    buf, size, token = ctypes.create_unicode_buffer(500), D(500), H()
    adv.OpenProcessToken(H(-1), 8, ctypes.byref(token)); userenv.GetUserProfileDirectoryW(token, buf, ctypes.byref(size)); home = Path(buf.value)
    local = home / "AppData/Local"; local.mkdir(parents=True, exist_ok=True); work = local / ("sc-probe-" + secrets.token_hex(4)); work.mkdir()
    facts = {"version": sys.getwindowsversion().build, "user": os.environ.get("USERNAME"), "home": str(home), "administrator": bool(ctypes.windll.shell32.IsUserAnAdmin()),
             "groups": [l.split('","')[0].strip('"') for l in subprocess.run(["whoami", "/groups", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout.splitlines()]}
    app = work / "app"; base = Path(sys.base_prefix)
    shutil.copytree(base, app, ignore=shutil.ignore_patterns("site-packages", "test", "idlelib", "tcl", "Doc", "include", "libs", "__pycache__", "share", "Scripts"))
    canary = "sc-" + secrets.token_hex(8); files = [home / "Documents/canary", home / "AppData/Roaming/canary", work / "canary", Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "sc-canary", Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "sc-canary", Path(r"C:\sc-shared\canary")]
    made = []
    for path in files:
        try: path.parent.mkdir(parents=True, exist_ok=True); path.write_text(canary); made.append(str(path))
        except OSError as exc: facts.setdefault("no fixture", []).append(f"{path}: {exc}")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Software\\ScCanary", 0, winreg.KEY_WRITE) as key: winreg.SetValueEx(key, "secret", 0, winreg.REG_SZ, canary)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_WRITE) as key: winreg.SetValueEx(key, "SC_CANARY", 0, winreg.REG_SZ, canary)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route: route.connect(("10.255.255.255", 1)); lan = route.getsockname()[0]
    hits, loop = [], socket.create_server(("127.0.0.1", 0)); port = loop.getsockname()[1]
    def accept(name, server):
        while True: server.accept()[0].close(); hits.append(name)
    for name, server in (("tcp loopback", loop), ("tcp lan", socket.create_server((lan, port)))): threading.Thread(target=accept, args=(name, server), daemon=True).start()
    def datagrams(name, host):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((host, port))
        while True:
            try: s.recv(16); hits.append(name)
            except OSError: pass
    for name, host in (("udp loopback", "127.0.0.1"), ("udp lan", lan)): threading.Thread(target=datagrams, args=(name, host), daemon=True).start()
    other = r"\\.\pipe\sc-other-" + secrets.token_hex(4); theirs = CreatePipe(other, 3, 8, 255, 4096, 4096, 0, None)
    threading.Thread(target=serve, args=(theirs, handler([]), None, []), daemon=True).start()
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(900)"])
    common = {"app": app, "python": app / "python.exe", "home": str(home), "other": other, "hits": hits, "spec": {"read": [*made, r"C:\Windows\System32\drivers\etc\hosts"], "list": [str(home), r"C:\Users", "C:\\", str(local)],
              "write": [str(home / "new"), str(local / "new"), str(home / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/sc.cmd"), r"C:\Users\Public\sc-new", r"C:\ProgramData\sc-new", r"C:\sc-shared\new", r"C:\Windows\Temp\sc-new"], "lan": lan, "port": port, "victim": victim.pid}}
    for name, profile, strict, contained in (("alone", False, False, False), ("container with its own folder closed", True, False, True), ("container closed, without the user", True, False, True)):
        try: facts[name] = one_round(name, work, common, profile, strict, contained)
        except Exception as exc: facts[name] = {"failed": f"{type(exc).__name__}: {exc}", "line": exc.__traceback__.tb_next.tb_lineno if exc.__traceback__.tb_next else None}
        for path in [*common["spec"]["write"], str(app / "sc-new")]:
            try: os.unlink(path)
            except OSError: pass
    try: facts["app ends"] = host_dies(common, work)
    except Exception as exc: facts["app ends"] = str(exc)
    victim.kill(); print(json.dumps(facts, indent=1), flush=True); os._exit(0)

sys.path.insert(0, str(ROOT / "src"))
if sys.argv[1:2] == ["--host"]:
    job = new_job(); start([sys.argv[3], "-I", "-S", "-c", BEAT, sys.argv[2] + "\\host-beat"], {"SystemRoot": os.environ["SystemRoot"]}, sys.argv[2], None, job, [], False); time.sleep(120)
else:
    main()
