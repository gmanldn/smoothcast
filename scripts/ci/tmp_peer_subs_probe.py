"""Temporary (#10756): how much of a film FFmpeg reads before it draws a text or a picture subtitle."""
import http.server, os, pathlib, re, subprocess, tempfile, threading

served = {}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = ROOT / self.path.strip("/").split("?")[0]
        size = path.stat().st_size
        m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "bytes=0-")
        first, last = int(m[1]), int(m[2] or size - 1)
        self.send_response(206)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.send_header("Content-Length", str(last - first + 1))
        self.end_headers()
        with path.open("rb") as f:
            f.seek(first)
            left = last - first + 1
            try:
                while left and (data := f.read(min(65536, left))):
                    self.wfile.write(data)
                    left -= len(data)
                    served[self.path] = served.get(self.path, 0) + len(data)
            except OSError:
                self.close_connection = True


ROOT = pathlib.Path(tempfile.mkdtemp())
srt = ROOT / "a.srt"
srt.write_text("".join(f"{i+1}\n00:{i//60:02}:{i%60:02},000 --> 00:{i//60:02}:{i%60:02},900\nline {i}\n\n" for i in range(600)))
film = ROOT / "film.mkv"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=600",
                "-i", str(srt), "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "3M", "-c:s", "srt", str(film)], check=True)
pics = ROOT / "pics.mkv"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(film), "-f", "lavfi", "-i", "color=red@0.5:size=1280x720:rate=1:duration=1",
                "-map", "0:v", "-map", "0:s", "-c:v", "copy", "-c:s", "dvdsub", "-s", "1280x720", str(pics)], check=False)
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
print("film bytes", film.stat().st_size)


def run(label, name, extra):
    served.clear()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", f"{base}/{name}?video", *extra, "-frames:v", "50", "-an", "-f", "null", "-"], check=True)
    print(label, served, flush=True)


run("no subtitles", "film.mkv", [])
esc = f"{base}/film.mkv?text".replace(":", "\\\\:")
run("text subtitles", "film.mkv", ["-vf", f"subtitles=filename={esc}:si=0"])
if pics.exists() and pics.stat().st_size > 1000:
    run("picture subtitles", "pics.mkv", ["-filter_complex", "[0:v][0:s:0]overlay"])
else:
    print("no picture-subtitle fixture could be made")
os._exit(0)
