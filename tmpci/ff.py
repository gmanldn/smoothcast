"""Temporary: what the proposed sound padding does to FFmpeg's HLS output. Standard library only. Never merged."""
import json, os, re, shutil, subprocess, sys, tempfile, time
from array import array
from pathlib import Path

T = Path(tempfile.mkdtemp())
V = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-pix_fmt", "yuv420p", "-profile:v", "high", "-level:v", "4.1",
     "-force_key_frames", "expr:gte(t,n_forced*2)"]
A = ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
FILL = "aresample=async=1:first_pts=0"
VERSION = tuple(map(int, re.search(r"version n?(\d+)\.(\d+)", subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout).groups()))


def sh(*a, **k):
    return subprocess.run([str(x) for x in a], check=True, **k)


def probe(path, *what):
    return json.loads(sh("ffprobe", "-v", "error", *what, "-of", "json", path, capture_output=True, text=True).stdout)


def make(name, seconds, video=("-f", "lavfi", "-i", "testsrc2=s=320x180:r=24"), sound="sine=r=48000", slen=None, vlen=None, extra=()):
    out = T / name
    video = list(video)
    if vlen:
        video = ["-t", str(vlen), *video]
    snd = (["-t", str(slen)] if slen else []) + ["-f", "lavfi", "-i", sound]
    sh("ffmpeg", "-v", "error", "-y", *video, *snd, *extra, "-t", seconds, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "flac", out)
    return out


def encode(src, start, total, mode, *, speed=1.0, pace=False, seconds=None, cores=None, keep=0, sound_only_filters=()):
    """One HLS encode as start_transcode builds it. Returns the folder and the facts of the run."""
    root = Path(tempfile.mkdtemp(dir=T))
    first = int(start / speed // 2)
    ss = first * 2 * speed
    chain = list(sound_only_filters)
    if speed != 1.0:
        chain.append(f"atempo={speed}")
    shortest = []
    if mode == "whole":
        chain = [FILL, *chain, f"apad=whole_dur={total / speed - first * 2:.3f}"]
    elif mode == "shortest":
        chain, shortest = [FILL, *chain, "apad"], ["-shortest"]
    elif mode == "fill":
        chain = [FILL, *chain]
    args = (["taskset", "-c", cores] if cores else []) + ["ffmpeg", "-v", "error", "-ss", ss]
    if pace:
        args += ["-readrate", speed] + (["-readrate_initial_burst", 10] if VERSION >= (6, 1) else [])
    args += ["-i", src, "-map", "0:v:0", "-map", "0:a:0", *V]
    if speed != 1.0:
        args += ["-vf", f"setpts=PTS/{speed}"]
    args += (["-af", ",".join(chain)] if chain else []) + A + shortest
    args += ["-f", "hls", "-hls_time", 2, "-hls_list_size", keep, "-hls_flags",
             "delete_segments+independent_segments" if keep else "independent_segments",
             "-output_ts_offset", first * 2, "-hls_segment_filename", root / "s%05d.ts", root / "m.m3u8"]
    began, peak, hung = time.monotonic(), 0, False
    p = subprocess.Popen([str(x) for x in args], cwd=root)
    limit = seconds or 900
    while p.poll() is None:
        try:
            pid = p.pid
            kids = Path(f"/proc/{pid}/status").read_text()
            peak = max(peak, int(re.search(r"VmHWM:\s+(\d+)", kids).group(1)) // 1024)
        except (OSError, AttributeError):
            pass
        if time.monotonic() - began > limit:
            hung = seconds is None
            p.kill()
            break
        time.sleep(0.1)
    p.wait()
    return root, {"exit": p.returncode, "took_s": round(time.monotonic() - began, 1), "peak_mb": peak, "hung": hung, "first": first}


def spans(path):
    got = {"video": [], "audio": []}
    for q in probe(path, "-show_entries", "packet=codec_type,pts_time").get("packets", []):
        if "pts_time" in q:
            got[q["codec_type"]].append(float(q["pts_time"]))
    return {k: (round(min(v), 2), round(max(v), 2)) if v else None for k, v in got.items()}


def layout(root, facts, total, speed=1.0, sample=None):
    """Do segments hold what the list promises: both tracks, near the same time, and the right number?"""
    files = sorted(root.glob("s*.ts"))
    whole, rest = divmod(total / speed, 2)
    facts["segments"], facts["promised"] = len(files), int(whole) + (rest >= 0.25) - facts["first"]
    looked = files if len(files) <= 80 else files[:15] + files[len(files) // 2:len(files) // 2 + 5] + files[-15:]
    bad, worst = [], 0
    for f in looked:
        s = spans(f)
        if not s["video"] or not s["audio"]:
            bad.append([f.name, s])
        else:
            worst = max(worst, abs(s["video"][0] - s["audio"][0]), abs(s["video"][1] - s["audio"][1]))
    facts["segments_missing_a_track"] = len(bad)
    facts["first_missing"] = bad[:2]
    facts["worst_edge_gap_s"] = round(worst, 2)
    facts["last_segment"] = spans(files[-1]) if files else None
    return facts


def say(what, **facts):
    print("FF", ".".join(map(str, VERSION)), what, json.dumps(facts), flush=True)


def endings():
    films = {
        "normal 60 s": (make("n.mkv", 60), 60.0),
        "sound ends at 20 s of 60": (make("e.mkv", 60, slen=20), 60.0),
        "sound ends 1 s early": (make("e1.mkv", 60, slen=59), 60.0),
        "sound starts at 5 s": (make("l.mkv", 60, extra=("-af", "adelay=0")) if False else late(60), 60.0),
        "sound has a hole 20-30 s": (hole(60), 60.0),
        "picture ends 7 s before the sound": (make("v.mkv", 60, vlen=53), 60.0),
        "length overstated by 30 s": (make("o.mkv", 60), 90.0),
    }
    for label, (src, total) in films.items():
        for mode in ("none", "fill", "whole", "shortest"):
            for start in (0, 41.3):
                root, facts = encode(src, start, total, mode, seconds=None)
                say("END", film=label, mode=mode, start=start, **layout(root, facts, total))
                shutil.rmtree(root)
    src = films["normal 60 s"][0]
    for start in (57.0, 58.1, 59.5, 59.9):
        for mode in ("none", "whole", "shortest"):
            root, facts = encode(src, start, 60.0, mode)
            say("NEAR-END", start=start, mode=mode, **layout(root, facts, 60.0))
            shutil.rmtree(root)


def late(seconds):
    out = T / "late.mkv"
    sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24", "-itsoffset", 5, "-f", "lavfi", "-i",
       "sine=r=48000", "-t", seconds, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "flac", out)
    return out


def hole(seconds, name="hole.mkv", video="testsrc2=s=320x180:r=24", sound="sine=r=48000"):
    out = T / name
    sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", video, "-f", "lavfi", "-i", sound, "-af",
       "aselect='not(between(t,20,30))'", "-t", seconds, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "pcm_s16le", out)
    return out


def memory():
    src = make("long.mkv", 7200, video=("-f", "lavfi", "-i", "testsrc2=s=160x90:r=24"), slen=10)
    for mode in ("none", "whole", "shortest"):
        root, facts = encode(src, 0, 7200.0, mode, seconds=45, pace=True, keep=24)
        facts["files_kept"] = len(list(root.glob("s*.ts")))
        facts["bytes_kept_mb"] = round(sum(f.stat().st_size for f in root.glob("s*.ts")) / 1e6, 1)
        newest = sorted(root.glob("s*.ts"))[:-1]
        facts["newest"] = spans(newest[-1]) if newest else None
        say("2H sound ends at 10 s, real-time pace, 45 s", mode=mode, **facts)
        shutil.rmtree(root)
        root, facts = encode(src, 0, 7200.0, mode)
        say("2H sound ends at 10 s, full speed", mode=mode, **layout(root, facts, 7200.0))
        shutil.rmtree(root)


def cost():
    src = make("hd.mkv", 40, video=("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=24,noise=alls=8:allf=t"))
    for _ in range(3):
        for mode in ("none", "whole", "shortest"):
            root, facts = encode(src, 0, 40.0, mode, cores="0,1")
            say("COST 1080p, 40 s of film, two cores, full speed", mode=mode, took_s=facts["took_s"], peak_mb=facts["peak_mb"],
                speed=round(40 / facts["took_s"], 2))
            shutil.rmtree(root)


def marks(root):
    """Seconds of each flash and beep in the finished stream, from the decoder's own clock."""
    joined = root / "all.ts"
    with joined.open("wb") as out:
        for f in sorted(root.glob("s*.ts")):
            out.write(f.read_bytes())
    log = sh("ffmpeg", "-hide_banner", "-copyts", "-i", joined, "-map", "0:v", "-vf", "showinfo", "-f", "null", "-", capture_output=True, text=True).stderr
    flashes, before = [], False
    for t, y in re.findall(r"pts_time:\s*([\d.]+).*?mean:\[(\d+)", log):
        bright = int(y) > 128
        if bright and not before:
            flashes.append(float(t))
        before = bright
    log = sh("ffmpeg", "-hide_banner", "-copyts", "-i", joined, "-map", "0:a", "-af", "ashowinfo", "-f", "null", "-", capture_output=True, text=True).stderr
    frames = [(float(t), int(n)) for t, n in re.findall(r"pts_time:\s*([\d.]+).*?nb_samples:(\d+)", log)]
    rate = int(re.search(r"rate:(\d+)", log).group(1))
    pcm = array("h", sh("ffmpeg", "-v", "error", "-copyts", "-i", joined, "-map", "0:a", "-ac", 1, "-f", "s16le", "-", capture_output=True).stdout)
    beeps, quiet, at, jump = [], rate, 0, 0.0
    for n, (t, count) in enumerate(frames):
        if n:
            jump = max(jump, abs(t - frames[n - 1][0] - frames[n - 1][1] / rate))
        for i in range(at, min(at + count, len(pcm))):
            if abs(pcm[i]) > 3000:
                if quiet > rate // 4:
                    beeps.append(t + (i - at) / rate)
                quiet = 0
            else:
                quiet += 1
        at += count
    return flashes, beeps, {"largest_jump_in_sound_clock_s": round(jump, 3)}


def sync():
    flash = "color=black:s=320x180:r=24,drawbox=enable='lt(mod(t,1),0.03)':c=white:t=fill"
    beep = "aevalsrc='if(lt(mod(t,1),0.05),0.8*sin(2*PI*1000*t),0)':s=48000"
    films = {"whole sound": T / "s.mkv", "hole 20-30 s": hole(60, "sh.mkv", flash, beep), "AC-3 5.1 at 44.1 kHz": T / "s3.mkv"}
    sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", flash, "-f", "lavfi", "-i", beep, "-t", 60, "-c:v", "libx264",
       "-preset", "ultrafast", "-c:a", "pcm_s16le", films["whole sound"])
    sh("ffmpeg", "-v", "error", "-y", "-i", films["whole sound"], "-c:v", "copy", "-c:a", "ac3", "-ac", 6, "-ar", 44100, films["AC-3 5.1 at 44.1 kHz"])
    for label, src in films.items():
        for speed in (1.0, 1.25):
            for start in (0, 14.0, 24.0, 40.0):
                row = {}
                for mode in ("none", "shortest"):
                    root, _ = encode(src, start, 60.0, mode, speed=speed)
                    flashes, beeps, more = marks(root)
                    shutil.rmtree(root)
                    late_by = [round((min(beeps, key=lambda b: abs(b - f)) - f) * 1000) for f in flashes if beeps and min(abs(b - f) for b in beeps) < 0.35]
                    row[mode] = {"pairs": len(late_by), "sound_after_picture_ms": [min(late_by), sorted(late_by)[len(late_by) // 2], max(late_by)] if late_by else None, **more}
                say("SYNC", film=label, speed=speed, start=start, **row)


def paced():
    """Real-time pace, as in the app: start-up time, the last seconds, and a skip past the end of the sound."""
    def watch(src, start, total, mode, seconds):
        began = time.monotonic()
        holder = {}
        import threading
        before = set(T.iterdir())
        def go():
            holder["r"] = encode(src, start, total, mode, seconds=seconds, pace=True, keep=24)
        t = threading.Thread(target=go); t.start()
        seen = {}
        while t.is_alive():
            new = [d for d in T.iterdir() if d not in before and d.is_dir()]
            if new and (new[0] / "m.m3u8").exists():
                n = (new[0] / "m.m3u8").read_text().count("#EXTINF")
                for want in (2, 5, 8):
                    if n >= want:
                        seen.setdefault(f"{want}_segments_after_s", round(time.monotonic() - began, 1))
            time.sleep(0.05)
        root, facts = holder["r"]
        facts.update(seen)
        layout(root, facts, total)
        shutil.rmtree(root)
        return {k: facts[k] for k in facts if k not in ("hung", "promised", "first")}
    hd = make("hd2.mkv", 60, video=("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24"))
    for _ in range(2):
        for mode in ("none", "fill", "shortest"):
            say("PACE normal film, first 20 s", mode=mode, **watch(hd, 30, 60.0, mode, 20))
    tail = make("tail.mkv", 30, slen=26.5)
    for mode in ("none", "shortest"):
        say("PACE sound ends 3.5 s before the picture, to the end", mode=mode, **watch(tail, 10, 30.0, mode, 60))
    gone = make("gone.mkv", 60, slen=20)
    for mode in ("none", "shortest"):
        say("PACE skip to 30 s, 10 s after the sound ended, to the end", mode=mode, **watch(gone, 30, 60.0, mode, 60))


for part in (sync, paced):
    try:
        part()
    except Exception as e:  # noqa: BLE001
        say("FAILED", part=part.__name__, error=repr(e)[:400], err=str(getattr(e, "stderr", ""))[-300:])
