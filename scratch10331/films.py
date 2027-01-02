"""How much memory ffprobe needs for ordinary large films, and whether the app still accepts them."""
import ctypes, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import media_probe_runner as mpr, media_tools, portal_local_probe as plp
MAKE, W = sys.argv[1] == "make", pathlib.Path(sys.argv[2]).resolve(); W.mkdir(exist_ok=True); MB = 1 << 20
print("ffprobe:", shutil.which("ffprobe"), subprocess.run(["ffprobe", "-version"], capture_output=True, text=True).stdout.splitlines()[0])

def ff(*args, out):
    if not MAKE: return
    t = time.monotonic()
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args), str(W / out)], capture_output=True, text=True)
    print(f"made {out}: rc={r.returncode} {time.monotonic()-t:.0f}s {(W/out).stat().st_size/MB if (W/out).exists() else 0:.1f} MB {r.stderr[-300:]}", flush=True)

def peak(path):
    args = media_tools.limited_probe(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", str(path)])
    if sys.platform == "darwin":
        r = subprocess.run(["/usr/bin/time", "-l", *args], capture_output=True, text=True)
        m = re.search(r"(\d+)\s+peak memory footprint", r.stderr)
        return int(m[1]) if m else -1
    if sys.platform == "win32":
        import process_memory as pm
        k = ctypes.WinDLL("kernel32", use_last_error=True); k.CreateJobObjectW.restype = ctypes.c_void_p
        h = ctypes.c_void_p(k.CreateJobObjectW(None, None)); info = pm._JobLimits()
        p = subprocess.Popen(args, stdout=subprocess.DEVNULL)
        assert k.AssignProcessToJobObject(h, ctypes.c_void_p(int(p._handle))); p.wait()
        assert k.QueryInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info), None)
        return info.peak_job
    r = subprocess.run(["/usr/bin/time", "-v", *args], capture_output=True, text=True)
    return int(re.search(r"Maximum resident set size \(kbytes\): (\d+)", r.stderr)[1]) * 1024

def free_after(path):
    """Windows: seconds until nobody holds the file any more, so nothing was left running."""
    if sys.platform != "win32": return ""
    t = time.monotonic()
    while time.monotonic() - t < 20:
        try:
            os.rename(path, str(path) + ".x"); os.rename(str(path) + ".x", path)
            return f", file free after {time.monotonic()-t:.2f} s"
        except PermissionError: time.sleep(.05)
    return ", FILE STILL HELD after 20 s"

limits, peaks = (media_tools.limit_memory, media_tools.start_limited), []
if sys.platform == "win32":  # an outer job without a limit counts the most any one process used inside the app's
    import process_memory as pm
    K = ctypes.WinDLL("kernel32", use_last_error=True); K.CreateJobObjectW.restype = ctypes.c_void_p
    def counted(proc, limit, real=media_tools.limit_memory):
        h = ctypes.c_void_p(K.CreateJobObjectW(None, None))
        peaks.append(h if K.AssignProcessToJobObject(h, ctypes.c_void_p(int(proc._handle))) else None)
        return real(proc, limit)
    limits = (counted, media_tools.start_limited)
def counted_peak():
    if not peaks or not peaks[-1]: return ""
    info = pm._JobLimits(); K.QueryInformationJobObject(peaks[-1], 9, ctypes.byref(info), ctypes.sizeof(info), None); peaks.clear()
    return f", used {info.peak_process/MB:.0f} MB"

def probe(path):
    peaks.clear()
    t = time.monotonic()
    try: said = f"accepted, {len(mpr._run_ffprobe_json(str(path), cancel=None)['streams'])} streams"
    except Exception as exc: said = f"REFUSED {exc}"
    said += f" in {time.monotonic()-t:.1f} s{counted_peak()}{free_after(path)}"
    t = time.monotonic(); route = bool(plp.probe(path, plp.worker._generation(path)))
    return f"{said}; browser route {route} in {time.monotonic()-t:.1f} s{free_after(path)}"

def check(name):
    path = W / name
    if MAKE: return
    if not path.exists() or not path.stat().st_size: print("MISSING", name); return
    t = time.monotonic(); used, limit = peak(path), media_tools.probe_memory(str(path)); took = time.monotonic() - t
    print(f"FILM {name:22} {path.stat().st_size/MB:8.1f} MB  needs {used/MB:7.1f} MB in {took:.1f} s  limit {limit/MB:7.1f} MB  {100*used/limit:5.1f}%", flush=True)
    media_tools.limit_memory, media_tools.start_limited = limits
    print("   with the limits:    ", probe(path), flush=True)
    media_tools.limit_memory, media_tools.start_limited = (lambda *_: False), (lambda args, _limit: args)
    print("   as on develop, none:", probe(path), flush=True)

sil = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
ff("-f", "lavfi", "-i", "testsrc2=s=64x64:r=60", "-t", 60, "-c:v", "libx264", "-preset", "ultrafast", "-g", 1, "-qp", 51, out="v1.mp4")
ff(*sil, "-t", 60, "-c:a", "aac", "-b:a", "16k", out="a.m4a")
loop = ["-stream_loop", -1, "-i", W / "v1.mp4", "-stream_loop", -1, "-i", W / "a.m4a", "-map", "0:v", *["-map", "1:a"] * 8, "-c", "copy", "-t", 43200]
ff(*loop, out="12h60fps8snd.mp4"); check("12h60fps8snd.mp4")
ff(*loop, "-movflags", "frag_keyframe+empty_moov", "-frag_duration", 2000000, out="12h60fps8snd-frag.mp4"); check("12h60fps8snd-frag.mp4")
ff(*loop, out="12h-every-frame-cue.mkv"); check("12h-every-frame-cue.mkv")
ff(*sil, "-t", 60, "-c:a", "truehd", "-strict", -2, out="t.thd")
for hours in (2, 5):
    ff("-stream_loop", -1, "-i", W / "t.thd", "-c", "copy", "-strict", -2, "-t", hours * 3600, out=f"truehd{hours}h.mp4"); check(f"truehd{hours}h.mp4")
if MAKE: (W / "s.srt").write_text("".join(f"{n}\n00:{n//60:02}:{n%60:02},000 --> 00:{n//60:02}:{n%60:02},900\nLine {n}\n\n" for n in range(1, 1200)))
for name, size, rate, secs in (("4k", "3840x2160", 24, 5), ("8k", "7680x4320", 24, 1)):
    ff("-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}", "-t", secs, "-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error:bframes=4:b-pyramid=1", "-tag:v", "hvc1", out=f"{name}hevc.mp4"); check(f"{name}hevc.mp4")
ff("-i", W / "4khevc.mp4", "-i", W / "a.m4a", "-i", W / "s.srt", "-map", "0:v", *["-map", "1:a"] * 16, *["-map", "2:s"] * 32, "-c", "copy", "-c:s", "srt", out="4khevc-49tracks.mkv"); check("4khevc-49tracks.mkv")
# What people may really have: 24 fps, TrueHD, one AC-3 and two AAC tracks, as an extended film and an ordinary one.
ff("-f", "lavfi", "-i", "testsrc2=s=64x64:r=24", "-t", 60, "-c:v", "libx264", "-preset", "ultrafast", "-qp", 51, out="v24.mp4")
ff(*sil, "-t", 60, "-c:a", "ac3", "-b:a", "64k", out="c.ac3")
for name, seconds in (("film2h45", 9900), ("film4h11", 15060)):
    parts = [x for f in ("v24.mp4", "t.thd", "c.ac3", "a.m4a") for x in ("-stream_loop", -1, "-i", W / f)]
    parts += ["-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:a", "-map", "3:a", "-c", "copy", "-strict", -2, "-t", seconds]
    for suffix, more in ((".mp4", []), ("-frag.mp4", ["-movflags", "frag_keyframe+delay_moov"]), (".mkv", [])):
        ff(*parts, *more, out=name + suffix); check(name + suffix)
