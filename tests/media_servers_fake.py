"""A media server on loopback that gives the answers a genuine Jellyfin, Emby and Plex gave.

``tests/data/media_servers_recorded.json`` holds those answers. What is made up here is only which
one comes next: the app reports the film once told to play it, and pauses when told to.
"""
import copy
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
    ROOM_READS, ROOM_TELLS = "/Videos/", "/Sessions/Playing"
    def __init__(self, kind="jellyfin", host="127.0.0.1"):
        self.said, self.kind = copy.deepcopy(RECORDED[kind]), kind      # a test may change what this one says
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
                if parts.path == fake.film_path:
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

    @property
    def film_path(self):
        return f"/Videos/{self.film}/stream"

    @property
    def signing_in(self):
        return {"name": "host", "password": PASSWORD}

    def token_of(self, headers):
        return headers.get("Authorization", "").partition('Token="')[2].partition('"')[0]

    @property
    def place(self):
        """Where the recorded film says how far it was seen: ``(row, key, how many make a second)``."""
        return self.said["film"]["Items"][0]["UserData"], "PlaybackPositionTicks", 10**7

    @property
    def file(self):
        """Where it says what kind of file the film is: ``(row, key)``."""
        return self.said["film"]["Items"][0]["MediaSources"][0], "Container"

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

    def plays(self):
        return {body["PlaySessionId"] for _m, path, _q, _h, body in list(self.asked) if path.startswith(self.ROOM_TELLS)}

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


class FakePlex(FakeServer):
    """The same film on Plex. ``lets_in`` is a server that asks this computer for no token, as an unclaimed one does."""
    ROOM_READS, ROOM_TELLS = "/library/parts/", "/:/timeline"
    TOKEN = "recorded-token-1"

    def __init__(self, host="127.0.0.1"):
        super().__init__("plex", host)
        self.lets_in = False

    @property
    def row(self):
        return self.said["film"]["MediaContainer"]["Metadata"][0]

    @property
    def film(self):
        return self.row["ratingKey"]

    @property
    def app(self):
        return "no-app"

    @property
    def film_path(self):
        return self.file[0]["key"]

    @property
    def signing_in(self):
        return {"kind": "plex", "password": "" if self.lets_in else self.TOKEN}

    def token_of(self, headers):
        return headers.get("X-Plex-Token", "")

    @property
    def place(self):
        return self.row, "viewOffset", 1000

    @property
    def file(self):
        return self.row["Media"][0]["Part"][0], "container"

    def answer(self, method, path, query, body):
        said = self.said
        if path == "/identity":
            return 200, said["identity"]
        if not self.lets_in and self.token_of(self.asked[-1][3]) != self.TOKEN:
            return 401, b"<html><head><title>Unauthorized</title></head></html>"
        if path in ("/", "/library/sections"):
            return 200, said["root" if path == "/" else "sections"]
        if path == "/library/all":
            return 200, self.page(said["latest" if query["sort"].startswith("addedAt") else "everything"], query)
        if path == "/hubs/continueWatching/items":
            return 200, self.page(said["unfinished"], query)
        if path == "/library/search":
            return 200, said["search"]
        if path.startswith("/library/metadata/"):
            ident, _, more = path.removeprefix("/library/metadata/").partition("/")
            if more == "allLeaves":
                return 200, self.page(said["episodes"], query)
            if ident == self.film:
                return 200, said["film"]
            found = [row for row in said["everything"]["MediaContainer"]["Metadata"] if row["ratingKey"] == ident]
            return (200, {"MediaContainer": {"Metadata": found}}) if found else (404, b"")
        if path == "/photo/:/transcode":
            return 200, JPEG
        if path == "/:/timeline":
            return 200, {"MediaContainer": {"size": 0, "playbackState": "progress"}}
        if path.startswith("/library/streams/"):
            found = self.words.get(int(path.rpartition("/")[2]))
            return (200, found) if found is not None else (501, b"")
        return 404, b""

    @staticmethod
    def page(box, query):
        rows = box["MediaContainer"]["Metadata"]
        first, count = int(query["X-Plex-Container-Start"]), int(query["X-Plex-Container-Size"])
        part = rows[first:first + count]
        return {"MediaContainer": {"size": len(part), "totalSize": len(rows), "offset": first, "Metadata": part}}

    def heard(self):
        """In Jellyfin's words: Plex calls the start and every later word of a viewing "playing"."""
        found, seen = [], set()
        for _m, path, query, headers, _b in list(self.asked):
            if path == "/:/timeline":
                play = headers["X-Plex-Session-Identifier"]
                event = "Stopped" if query["state"] == "stopped" else "Progress" if play in seen else "Playing"
                seen.add(play)
                found.append((event, round(int(query["time"]) / 1000, 1), query["state"] == "paused"))
        return found

    def plays(self):
        return {headers["X-Plex-Session-Identifier"] for _m, path, _q, headers, _b in list(self.asked)
                if path == self.ROOM_TELLS}


def server_of(kind):
    return FakePlex() if kind == "plex" else FakeServer(kind)


def until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.01)
    return found
