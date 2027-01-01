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
import sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import make_media_corpus
name = 'h264_dvd_bitmap_subs.mkv'
entry, = make_media_corpus.generate(ROOT, only={name})['files']
assert entry['generated'], entry
subprocess.run(['ffmpeg', '-v', 'error', '-y', '-stream_loop', '30', '-i', str(ROOT / name), '-map', '0', '-c', 'copy', str(ROOT / 'pics.mkv')], check=True)
print(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name:format=duration,size', '-of', 'compact', str(ROOT / 'pics.mkv')], capture_output=True, text=True).stdout)
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
def run(label, name, extra, at):
    served.clear()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", at, "-i", f"{base}/{name}?video", *extra, "-frames:v", "50", "-an", "-f", "null", "-"], check=True)
    print(label, served, flush=True)


for at in ('0', '20'):
    run(f'no subtitles from {at}', 'pics.mkv', ['-map', '0:v'], at)
    run(f'picture subtitles from {at}', 'pics.mkv', ['-filter_complex', '[0:v][0:s:0]overlay=eof_action=pass:repeatlast=0'], at)
os._exit(0)

