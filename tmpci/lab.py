"""Temporary: Google's own players (Shaka, MPL) against the real stream server in Chrome. Never merged."""
import http.client, json, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, "src")
import hls_timeline, server  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

T = "a" * 32
TOTAL, START = 600.0, 401.3
SHAKA = "https://ajax.googleapis.com/ajax/libs/shaka-player/4.15.56/shaka-player.compiled.js"
MPL = "https://www.gstatic.com/cast/sdk/libs/mediaplayer/1.0.0/media_player.js"
CODEC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-pix_fmt", "yuv420p", "-profile:v", "high",
         "-level:v", "4.1"]
KEYS = ["-force_key_frames", "expr:gte(t,n_forced*2)"]
AUDIO = ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
HLS = ["-f", "hls", "-hls_time", "2", "-hls_list_size", "24", "-hls_flags", "delete_segments+independent_segments"]


def run(*a, **k):
    return subprocess.run([str(x) for x in a], check=True, **k)


def film(path, seconds, size="640x360", late=0, extra=()):
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=24", "-itsoffset", late, "-f", "lavfi",
        "-i", "sine=r=48000", *extra, "-t", seconds, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", path)
    return path


def encoder(src, root, start, rate=True, pad=()):
    first = int(start // 2)
    pace = ["-readrate", "1", "-readrate_initial_burst", "10"] if rate else []
    return subprocess.Popen(
        ["ffmpeg", "-v", "error", "-ss", str(first * 2), *pace, "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", *CODEC,
         *KEYS, *pad, *AUDIO, *HLS, "-output_ts_offset", str(first * 2), "-hls_segment_filename",
         str(root / f"segment-{T}-%05d.ts"), str(root / f"movie-{T}.m3u8")], cwd=root)


def segment0(src, out, prefix=()):
    run(*prefix, "ffmpeg", "-v", "error", "-y", "-ss", "0", "-i", src, "-map", "0:v:0", "-map", "0:a:0", "-t", "2",
        *CODEC, *KEYS, *AUDIO, "-f", "mpegts", out)


class Lab(server.H):
    variant, log, t0, zero = "", [], 0.0, None

    def _serve_timeline(self, head, policy, *, cors):
        name = self.path.lstrip("/").replace(T, "T")
        row = [round(time.monotonic() - Lab.t0, 1), name, None, None]
        Lab.log.append(row)
        self._row = row
        try:
            self._answer(head, policy, cors)
        finally:
            row[3] = round(time.monotonic() - Lab.t0, 1)

    def send_response(self, code, message=None):
        if getattr(self, "_row", None):
            self._row[2] = code
        super().send_response(code, message)

    def _text(self, body):
        self.send_response(200)
        self._send_cast_cors()
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _answer(self, head, policy, cors):
        v, zero, first = Lab.variant, self.path.endswith("-00000.ts"), policy.timeline.first
        if v == "master" and self.path == f"/movie-{T}.m3u8":
            return self._text((
                "#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-INDEPENDENT-SEGMENTS\n#EXT-X-STREAM-INF:BANDWIDTH=8000000,"
                'CODECS="avc1.640029,mp4a.40.2",CLOSED-CAPTIONS=NONE\n' f"movie-{T}-fmp4.m3u8\n").encode())
        if v == "gap" and self.path.endswith(".m3u8"):
            rows, n = [], 0
            for line in policy.timeline.playlist(T).decode().splitlines():
                if line.startswith("segment-"):
                    if n < first:
                        rows.append("#EXT-X-GAP")
                    n += 1
                rows.append(line)
            return self._text(("\n".join(rows) + "\n").encode())
        if v == "real0" and zero:
            data = Lab.zero.read_bytes()
            self.send_response(200)
            self._send_cast_cors()
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return None
        if v == "alias0" and zero:
            return self._serve_media(head, cors=cors, local=f"segment-{T}-00000.ts")
        return super()._serve_timeline(head, policy, cors=cors)


PAGE = """<video id=v muted playsinline width=320></video><script src="%s"></script><script>
const v=document.getElementById('v'); window.errs=[]; v.onerror=()=>errs.push('video '+(v.error&&v.error.message));
window.say=()=>({t:+v.currentTime.toFixed(1),state:v.readyState,dur:+(v.duration||0).toFixed(1),seeking:v.seeking,
 vframes:v.getVideoPlaybackQuality().totalVideoFrames,abytes:v.webkitAudioDecodedByteCount,errs:errs.slice(0,3),
 tracks:window.p&&p.getVariantTracks?p.getVariantTracks().map(x=>x.codecs):null,
 buf:[...Array(v.buffered.length).keys()].map(i=>[+v.buffered.start(i).toFixed(1),+v.buffered.end(i).toFixed(1)])});
window.go=(kind,url,at)=>{
 if(kind=='shaka'){shaka.polyfill.installAll();const r={maxAttempts:4,baseDelay:400,backoffFactor:2,timeout:30000};
  window.p=new shaka.Player();p.addEventListener('error',e=>errs.push('shaka '+e.detail.code));
  p.attach(v).then(()=>{p.configure({manifest:{retryParameters:r},streaming:{rebufferingGoal:10,retryParameters:r,stallThreshold:5}});
  return p.load(url,at,'application/vnd.apple.mpegurl')}).then(()=>v.play()).catch(e=>errs.push('load '+e.code+' '+e));}
 else{const h=new cast.player.api.Host({mediaElement:v,url:url});h.onError=(c,r)=>errs.push('mpl '+c+' '+(r&&r.errorCode));
  window.p=new cast.player.api.Player(h);p.load(cast.player.api.CreateHlsStreamingProtocol(h),at);v.play().catch(e=>errs.push(''+e));}
};</script>"""


def trial(browser, kind, variant, src, zero, label, wait=45, seeks=True, START=START, pad=()):
    root = Path(tempfile.mkdtemp())
    server.ROOT = root
    timeline = hls_timeline.plan(TOTAL, START, 1.0)
    server.write_policy(root, server.AccessPolicy(token=T, timeline=timeline))
    Lab.variant, Lab.log, Lab.zero = variant, [], zero
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), Lab)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    ff = encoder(src, root, START, pad=pad)
    page = browser.new_page()
    out = {"player": kind, "variant": variant, "film": label, "start": START, "pad": " ".join(pad)}
    try:
        while not (root / f"segment-{T}-00002.ts").exists():
            time.sleep(0.05)
        html = PAGE % (SHAKA if kind == "shaka" else MPL)
        page.route("https://www.gstatic.com/lab.html",
                   lambda r: r.fulfill(body=html, content_type="text/html"))
        page.goto("https://www.gstatic.com/lab.html")
        Lab.t0 = time.monotonic()
        page.evaluate("([k,u,a])=>go(k,u,a)", [kind, f"http://127.0.0.1:{httpd.server_port}/movie-{T}.m3u8", START])
        began, played = time.monotonic(), None
        while time.monotonic() - began < wait:
            s = page.evaluate("say()")
            if s["t"] > START + 8 and s["state"] >= 3:
                played = round(time.monotonic() - began, 1)
                break
            if any(e.startswith("load") for e in s["errs"]):
                break
            page.evaluate("()=>{const v=document.getElementById('v');if(v.paused&&v.readyState>2)v.play().catch(()=>0)}")
            page.wait_for_timeout(200)
        out.update(played_after_s=played, state=page.evaluate("say()"), requests=Lab.log[:12])
        if played and seeks:
            for where in (20, 580):
                mark = len(Lab.log)
                page.evaluate("t=>{document.getElementById('v').currentTime=t}", where)
                seen = []
                for _ in range(6):
                    page.wait_for_timeout(700)
                    s = page.evaluate("say()")
                    seen.append([s["t"], s["state"], s["seeking"]])
                out[f"seek_{where}"] = {"reported": seen, "requests": [r[1] for r in Lab.log[mark:mark + 6]]}
    except Exception as e:  # noqa: BLE001
        out["lab_error"] = repr(e)[:500]
    finally:
        page.close()
        ff.kill()
        ff.wait()
        server.write_policy(root, server.AccessPolicy(token="b" * 32))
        httpd.shutdown()
        httpd.server_close()
        shutil.rmtree(root, ignore_errors=True)
    print("TRIAL", json.dumps(out), flush=True)


def facts(path):
    got = json.loads(run("ffprobe", "-v", "error", "-show_entries",
                         "stream=codec_name,profile,level,width,height,pix_fmt,sample_rate,channels,start_time:packet=codec_type,pts_time",
                         "-of", "json", path, capture_output=True, text=True).stdout)
    times = {}
    for p in got.get("packets", []):
        times.setdefault(p["codec_type"], []).append(float(p.get("pts_time", "nan")))
    return {"streams": got.get("streams"), "packets": {k: [len(t), min(t), max(t)] for k, t in times.items()},
            "bytes": Path(path).stat().st_size}


def fit(src, label, tmp):
    root = tmp / f"fit-{label}"
    root.mkdir()
    zero = tmp / f"zero-{label}.ts"
    segment0(src, zero)
    start0 = encoder(src, root, 0.0, rate=False)
    while not (root / f"segment-{T}-00001.ts").exists():
        time.sleep(0.02)
    start0.kill(); start0.wait()
    print("FIT", label, "separate segment 0", json.dumps(facts(zero)))
    print("FIT", label, "normal stream segment 0", json.dumps(facts(root / f"segment-{T}-00000.ts")))
    shutil.rmtree(root); root.mkdir()
    ff = encoder(src, root, START, rate=False)
    while not (root / f"segment-{T}-00001.ts").exists():
        time.sleep(0.02)
    ff.kill(); ff.wait()
    print("FIT", label, "first segment after skip", json.dumps(facts(root / f"segment-{T}-00000.ts")), flush=True)
    return zero


def cost(tmp):
    src = film(tmp / "hd.mkv", 60, "1920x1080", extra=["-vf", "noise=alls=12:allf=t"])
    two = ["taskset", "-c", "0,1"]
    for mode in ("alone", "together", "before", "alone", "together", "before"):
        root = tmp / "cost"
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir()
        began = time.monotonic()
        side, zero_s = None, None
        if mode == "before":
            segment0(src, root / "z.ts", two)
            zero_s = time.monotonic() - began
        ff = subprocess.Popen([*two, "ffmpeg", "-v", "error", "-ss", "30", "-readrate", "1", "-readrate_initial_burst", "10",
                               "-i", str(src), "-map", "0:v:0", "-map", "0:a:0", *CODEC, *KEYS, *AUDIO, *HLS,
                               "-hls_segment_filename", str(root / "s%05d.ts"), str(root / "m.m3u8")])
        if mode == "together":
            side = threading.Thread(target=lambda: segment0(src, root / "z.ts", two))
            side.start()
        while not (root / "m.m3u8").exists() or (root / "m.m3u8").read_text().count("#EXTINF") < 2:
            time.sleep(0.02)
        ready = time.monotonic() - began
        if side:
            side.join()
            zero_s = time.monotonic() - began
        ff.kill(); ff.wait()
        print("COST 1080p24 x264 on 2 cores", mode, "two segments ready", round(ready, 2), "s; segment 0 done",
              zero_s and round(zero_s, 2), flush=True)


def main():
    tmp = Path(tempfile.mkdtemp())
    src = film(tmp / "film.mkv", TOTAL)
    late = film(tmp / "late.mkv", TOTAL, late=5)
    early = tmp / "early.mkv"
    run("ffmpeg", "-v", "error", "-i", src, "-t", "406", "-i", src, "-map", "0:v", "-map", "1:a", "-c", "copy", early)
    silent = tmp / "silent.mkv"
    run("ffmpeg", "-v", "error", "-i", src, "-an", "-c", "copy", silent)
    zero = tmp / "zero.ts"
    segment0(src, zero)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True, args=[
            "--disable-web-security", "--autoplay-policy=no-user-gesture-required",
            "--disable-features=LocalNetworkAccessChecks,BlockInsecurePrivateNetworkRequests"])
        print("CHROME", browser.version)
        head = ["-af", "aresample=async=1:first_pts=0"]
        both = ["-af", "aresample=async=1:first_pts=0,apad", "-shortest"]
        for variant in ("as-is", "master"):
            for pad in (head, both):
                trial(browser, "shaka", variant, late, zero, "sound-starts-at-5s", wait=20, seeks=False, START=0.0, pad=pad)
        for variant, pad in (("as-is", ()), ("master", ()), ("master", both)):
            trial(browser, "shaka", variant, early, zero, "sound-ends-at-406s", wait=20, seeks=False, pad=pad)
        trial(browser, "shaka", "master", src, zero, "normal", wait=20, seeks=False, pad=both)
        browser.close()


main()
