"""What really limits a program's memory here. Prints one line for each try."""
import ctypes, os, pathlib, platform, subprocess, sys, tempfile, threading, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import media_tools
GROW, WORK = os.path.abspath(sys.argv[1]), pathlib.Path(tempfile.mkdtemp())
MB, MOST = 1 << 20, 3000
count = 0

def grow(name, prefix=(), mode="small", after=None, pause=None, quiet=False, system=0, **kw):
    global count
    count += 1
    log = WORK / f"{count}.txt"
    args = [*prefix, GROW, mode, str(MOST), str(log), *([str(pause)] if pause else [])]
    if system: args = media_tools.start_limited(args, system * MB)
    began = time.monotonic()
    try:
        proc = subprocess.Popen(args, stderr=subprocess.PIPE, **kw)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"{name:58} {mode:6} could not start: {exc}", flush=True); return None
    note = after(proc) if after else ""
    try:
        said = proc.communicate(timeout=120)[1]
    except subprocess.TimeoutExpired:
        proc.kill(); said = proc.communicate()[1]; note = f"{note} TIMED OUT"
    text = log.read_text().strip("\0 ") if log.exists() else "never ran"
    if not quiet:
        print(f"{name:58} {mode:6} {text:18} rc={proc.returncode} {time.monotonic()-began:.2f}s {note} {said.decode(errors='replace').strip()[:200]}", flush=True)
    return int(text.split()[0]) if text[:1].isdigit() else None

def app(limit_mb):
    def put(proc):
        t = time.perf_counter(); ok = media_tools.limit_memory(proc, limit_mb * MB)
        return f"limit_memory={ok} in {1000*(time.perf_counter()-t):.2f} ms"
    return put

print(platform.platform(), platform.machine(), "cpus", os.cpu_count(), "python", sys.version.split()[0])
for mode in ("small", "medium", "large"):
    grow("no limit", mode=mode)
for limit in (256, 1024):
    for mode in ("small", "medium", "large"):
        grow(f"all the app does, {limit} MB", mode=mode, after=app(limit), system=limit)
grow("limit 256 put on late, when 700 MB are in use", mode="medium", pause=700, after=lambda p: (time.sleep(1), app(256)(p))[1])

if sys.platform == "darwin":
    for flag in "vdm":
        for mb in (512,):
            for mode in ("small", "large"):
                grow(f"/bin/sh ulimit -{flag} {mb} MB", ["/bin/sh", "-c", f'ulimit -{flag} {mb*1024} || echo REFUSED >&2; ulimit -{flag} >&2; exec "$@"', "sh"], mode)
    setter = "import resource,sys,os\nk=getattr(resource,sys.argv[1]);n=int(sys.argv[2])<<20\ntry: resource.setrlimit(k,(n,n))\nexcept Exception as e: print('REFUSED',e,file=sys.stderr)\nprint(resource.getrlimit(k),file=sys.stderr,flush=True)\nos.execv(sys.argv[3],sys.argv[3:])"
    for kind, mb in (("RLIMIT_AS", 512), ("RLIMIT_AS", 1024), ("RLIMIT_AS", 8192), ("RLIMIT_DATA", 512), ("RLIMIT_RSS", 512)):
        grow(f"setrlimit {kind} {mb} MB then exec", [sys.executable, "-c", setter, kind, str(mb)], "medium")
    print(subprocess.run("man taskpolicy | col -b | grep -n -i -A4 -- '-m\\|memory'; /usr/sbin/taskpolicy 2>&1 | head -5", shell=True, capture_output=True, text=True).stdout)
    for mode in ("small", "large"):
        grow("taskpolicy -m 512", ["/usr/sbin/taskpolicy", "-m", "512"], mode)
    libc = ctypes.CDLL(None, use_errno=True)
    def jetsam(proc):
        r = libc.memorystatus_control(6, proc.pid, ctypes.c_uint32(512), None, ctypes.c_size_t(0))
        return f"memorystatus_control={r} errno={os.strerror(ctypes.get_errno()) if r else '-'}"
    grow("memorystatus_control task limit 512 from outside", mode="medium", after=jetsam)
    for busy in (0, 1, 4, 16):
        stop = threading.Event()
        def spin():
            n = 0
            while not stop.is_set(): n += 1
        for _ in range(busy): threading.Thread(target=spin, daemon=True).start()
        for limit in (256, 1024):
            for mode in ("small", "large"):
                for what, system_too in (("look only", 0), ("all the app does", limit)):
                    got = sorted(grow("", mode=mode, after=app(limit), quiet=True, system=system_too) for _ in range(20))
                    print(f"WATCH {what:16} limit {limit} MB, {mode}, {busy} busy threads: 20 runs reached min {got[0]} median {got[len(got)//2]} max {got[-1]} MB", flush=True)
        stop.set(); time.sleep(.2)
    # what watching costs the app
    sleeper = subprocess.Popen(["/bin/sleep", "10"]); before = time.process_time()
    media_tools.limit_memory(sleeper, 1 << 30); sleeper.wait()
    print(f"watching an idle program for 10 s costs {time.process_time()-before:.3f} s of processor time")

if sys.platform == "win32":
    import process_memory as pm
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = ctypes.c_void_p; k.CreateJobObjectW.restype = ctypes.c_void_p
    inside = ctypes.c_int(); k.IsProcessInJob(ctypes.c_void_p(k.GetCurrentProcess()), None, ctypes.byref(inside))
    print("this Python is in a job already:", bool(inside.value))
    def job(flags, mb, screen=False):
        h = k.CreateJobObjectW(None, None)
        r = pm._JobLimits(flags=flags, process_memory=mb * MB, job_memory=mb * MB)
        assert k.SetInformationJobObject(ctypes.c_void_p(h), 9, ctypes.byref(r), ctypes.sizeof(r))
        if screen:
            v = ctypes.c_uint32(0xFF); assert k.SetInformationJobObject(ctypes.c_void_p(h), 4, ctypes.byref(v), 4)
        return h
    def assign(h, proc):
        ok = k.AssignProcessToJobObject(ctypes.c_void_p(h), ctypes.c_void_p(int(proc._handle)))
        return f"assign={ok} error={0 if ok else ctypes.get_last_error()}"
    grow("whole-job limit 256 put on late, at 700 MB", mode="medium", pause=700, after=lambda p: (time.sleep(1), assign(job(0x2200, 256), p))[1])
    grow("a job with screen limits inside the app's job", mode="medium", after=lambda p: app(256)(p) + " then " + assign(job(0x2200, 256, True), p))
    grow("a job without screen limits inside the app's job", mode="medium", after=lambda p: app(256)(p) + " then " + assign(job(0x2200, 256), p))
