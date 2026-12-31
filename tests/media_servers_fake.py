"""A media server on loopback that gives the answers a genuine Jellyfin and Emby gave.

``tests/data/media_servers_recorded.json`` holds those answers. What is made up here is only which
one comes next: the app reports the film once told to play it, and pauses when told to.
"""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

RECORDED = json.loads((Path(__file__).parent / "data" / "media_servers_recorded.json").read_text(encoding="utf-8"))
PASSWORD = "right"
JPEG = b"\xff\xd8\xff\xe0" + b"picture" * 20


class FakeServer:
    def __init__(self, kind="jellyfin", host="127.0.0.1"):
        self.said, self.kind = RECORDED[kind], kind
        self.asked = []                         # (method, path, query, headers, body)
        self.state, self.code_typed, self.signed_out = "idle", False, False
        self.odd = None                         # a function that answers in place of the recording
        self.released = threading.Event()
        self.bytes, self.words = b"", {}        # the film's own file, and its subtitles by number
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                query = dict(parse_qsl(parts.query))
                fake.asked.append((self.command, parts.path, query, dict(self.headers), body))
                if fake.odd is not None and fake.odd(self):
                    return
                if parts.path == f"/Videos/{fake.film}/stream":
                    return fake.send_film(self)
                status, answer = fake.answer(self.command, parts.path, query, body)
                raw = answer if isinstance(answer, bytes) else b"" if answer is None else json.dumps(answer).encode()
                self.reply(status, raw)

            do_POST = do_GET

            def reply(self, status, raw=b"", **headers):
                self.send_response(status)
                for name, value in {"Content-Length": str(len(raw)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)

        class Listener(ThreadingHTTPServer):
            address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

        self.http = Listener((host, 0), Handler)
        self.http.daemon_threads = True
        self.address = f"{f'[{host}]' if ':' in host else host}:{self.http.server_address[1]}"
        self.thread = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def app(self):
        return self.said["sessions_idle"][0]["Id"]

    @property
    def film(self):
        return self.said["film"]["Items"][0]["Id"]

    def answer(self, method, path, query, body):
        said = self.said
        if path == "/System/Info/Public":
            return 200, said["info"]
        if path == "/Users/AuthenticateByName":
            return (200, said["sign_in"]) if body["Pw"] == PASSWORD else (401, b"Error")
        if path == "/QuickConnect/Initiate":
            return (200, said["quick_start"]) if "quick_start" in said else (404, b"")
        if path == "/QuickConnect/Connect":
            return 200, said["quick_done" if self.code_typed else "quick_waiting"]
        if path == "/Users/AuthenticateWithQuickConnect":
            return 200, said["sign_in"]
        if path == "/Sessions/Logout":
            self.signed_out = True
            return 204, None
        if path == "/Sessions":
            return 200, said["sessions_" + self.state]
        if path == "/Items":
            return 200, self.items(query)
        if path.endswith("/Images/Primary"):
            return 200, JPEG
        if method == "POST" and path.startswith(f"/Sessions/{self.app}/Playing"):
            word = path.rpartition("/")[2]
            self.state = {"Playing": "playing", "Unpause": "playing", "Pause": "paused", "Stop": "idle"}.get(
                word, self.state)
            return 204, None
        if method == "POST" and path.startswith("/Sessions/Playing"):
            return 204, None
        if path.startswith(f"/Videos/{self.film}/") and path.endswith("/Stream.srt"):
            found = self.words.get(int(path.split("/")[-2]))
            return (200, found) if found is not None else (404, b"")
        return 404, b""

    def send_film(self, handler):
        """A byte range of the film, as both servers answer it."""
        first, last = (int(n) for n in handler.headers["Range"].removeprefix("bytes=").split("-"))
        part = self.bytes[first:last + 1]
        handler.reply(206, part, **{"Content-Range": f"bytes {first}-{first + len(part) - 1}/{len(self.bytes)}"})

    def heard(self):
        """What the server was told about how far the film is: ``(event, seconds, paused)``."""
        return [(path.rpartition("/")[2], round(body["PositionTicks"] / 1e7, 1), body["IsPaused"])
                for method, path, _q, _h, body in list(self.asked)
                if method == "POST" and path.startswith("/Sessions/Playing")]

    def switch(self, on):
        """Off: every request is cut without an answer. The address stays."""
        self.odd = None if on else lambda handler: handler.connection.shutdown(socket.SHUT_RDWR) or True

    def items(self, query):
        if "ids" in query:
            return self.said["film"] if query["ids"] == self.film else {"Items": []}
        if "parentId" in query:
            return self.said["episodes"]
        if "searchTerm" in query:
            return self.said["search"]
        if "filters" in query:
            return self.said["unfinished"]
        return self.said["latest" if query["sortBy"].startswith("DateCreated") else "everything"]

    def told(self, start="/Sessions/"):
        """The orders the server was given, without the reads."""
        return [(path.partition(self.app + "/")[2], query) for method, path, query, _h, _b in list(self.asked)
                if method == "POST" and path.startswith(start) and self.app in path]

    def close(self):
        self.released.set()
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(5)


def until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.01)
    return found
