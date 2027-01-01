"""A house with TV apps in it, for tests: the real listener on loopback, and a small app that talks to it."""
import base64
import http.client
import json
import os
import socket
import struct
import urllib.parse
from pathlib import Path

import tv_apps
import tv_apps_http
import tv_apps_library

PIN = "482915"


class Films:
    """The library's contract over a few pretend films: name -> length in seconds."""

    def __init__(self, films, folder=None):
        self.folder = folder
        self.view = tv_apps_library.Item(tv_apps_library.item_id("CollectionFolder", "movies"), "CollectionFolder", "Movies",
                                         parent=tv_apps_library.ROOT_ID)
        self.films = {}
        for name, length in films.items():
            made = tv_apps_library.Item(tv_apps_library.item_id("Movie", name), "Movie", name, key=name,
                                        parent=self.view.id, row=self.row(name, length))
            self.films[made.id] = made

    @staticmethod
    def row(name, length):
        return {"duration": length, "rel_path": name + ".mkv"}

    def snapshot(self):
        tree = tv_apps_library.Snapshot()
        tree.items.update({self.view.id: self.view, **self.films})
        tree.children.update({item.id: tuple(self.children(item)) for item in tree.items.values()})
        tree.listed = tuple(self.films.values())
        return tree

    def named(self, name):
        return next(item for item in self.films.values() if item.name == name)

    def item(self, value):
        wanted = tv_apps_library.clean_id(value)
        return self.view if wanted == self.view.id else self.films.get(wanted)

    def items(self):
        return list(self.films.values())

    def add_series(self, name, *seasons):
        """Seasons are lists of episode names; all episodes last ten minutes."""
        def make(kind, title, parent, **more):
            made = tv_apps_library.Item(tv_apps_library.item_id(kind, title), kind, title, parent=parent, **more)
            self.films[made.id] = made
            return made
        series = make("Series", name, self.view.id)
        for number, episodes in enumerate(seasons, 1):
            season = make("Season", f"{name} {number}", series.id, series=series.id)
            for episode in episodes:
                make("Episode", episode, season.id, key=episode, row=self.row(episode, 600), series=series.id,
                     season=season.id)

    def add_album(self, name, by, songs, guests):
        """An artist with one album. *guests* names who sings on a song, and is an artist without an album."""
        def make(kind, title, parent, **more):
            made = tv_apps_library.Item(tv_apps_library.item_id(kind, title), kind, title, parent=parent, **more)
            self.films[made.id] = made
            return made
        album = make("MusicAlbum", name, make("MusicArtist", by, self.view.id).id)
        for song in songs:
            make("Audio", song, album.id, key=song, row=self.row(song, 200), artists=(guests.get(song, by),),
                 genres=("Folk",))
        for guest in guests.values():
            make("MusicArtist", guest, self.view.id)

    def children(self, item):
        return [found for found in self.films.values() if found.parent == item.id]

    def path(self, item):
        return Path(self.folder) / item.name if self.folder else None

    def facts(self, item):
        return dict(item.row or {})


class House:
    def __init__(self, state, films, *, start=True, folder=None):
        self.service = tv_apps.TvApps(("127.0.0.1", 0), state, lambda: None, check_pin=lambda _client, pin: pin == PIN)
        self.films = self.service.library = Films(films, folder)
        self.port = self.service.port
        self._started = start
        if start:
            self.service.start()

    def close(self):
        self.service.close(serving=self._started)

    def app(self, name="Ana", device="den"):
        told = {"client": "Test", "device": device, "deviceid": device, "version": "1", "token": ""}
        request = tv_apps_http.Request("POST", "/", {}, {}, b"", "127.0.0.1")
        token, session = self.service.auth.grant(request, name, told)
        return App(self, token, session)


class App:
    def __init__(self, house, token, session):
        self.house, self.token, self.session, self.id = house, token, session, session.id

    def call(self, method, path, body=None):
        link = http.client.HTTPConnection("127.0.0.1", self.house.port, timeout=10)
        try:
            link.request(method, path, None if body is None else json.dumps(body),
                         {"Authorization": f'MediaBrowser Token="{self.token}"'})
            answer = link.getresponse()
            data = answer.read()
            return answer.status, json.loads(data) if data[:1] in (b"{", b"[") else data
        finally:
            link.close()

    def play(self, kind, item, at, **more):
        path = {"start": "", "progress": "/Progress", "stop": "/Stopped"}[kind]
        told = {"ItemId": item.id, "CanSeek": True, "PlayMethod": "DirectPlay", **more}
        if at is not None:
            told["PositionTicks"] = round(at * 10_000_000)
        assert self.call("POST", f"/Sessions/Playing{path}", told)[0] == 204

    def saved(self, item):
        return self.house.service.store.play(self.session.user.id, item.saved_as)

    def connect(self):
        return Socket(self.house.port, f"/socket?api_key={self.token}&deviceId={urllib.parse.quote(self.session.device_id)}")


class Socket:
    """The app's end of the connection; frames are masked, as the RFC asks of a client."""

    def __init__(self, port, path, *, expect=101, early=b""):
        self.raw = socket.create_connection(("127.0.0.1", port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.raw.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: keep-alive, "
                         f"Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode() + early)
        self.file = self.raw.makefile("rb")
        status = int(self.file.readline().split()[1])
        while self.file.readline().strip():
            pass
        assert status == expect

    def frame(self, opcode, data=b"", *, final=True, masked=True):
        mask = os.urandom(4) if masked else b""
        size = len(data)
        head = (struct.pack("!BB", opcode | (0x80 if final else 0), size | 0x80 * masked) if size < 126 else
                struct.pack("!BBH", opcode | (0x80 if final else 0), 126 | 0x80 * masked, size) if size < 65536 else
                struct.pack("!BBQ", opcode | (0x80 if final else 0), 127 | 0x80 * masked, size))
        return head + mask + (bytes(b ^ mask[i % 4] for i, b in enumerate(data)) if masked else data)

    def put(self, *frames):
        self.raw.sendall(b"".join(frames))

    def say(self, kind, data=None):
        self.put(self.frame(1, json.dumps({"MessageType": kind, "Data": data}).encode()))

    def read(self):
        """(opcode, payload), or None once the server hung up."""
        try:
            head = self.file.read(2)
            if len(head) < 2:
                return None
            size = head[1] & 127
            if size == 126:
                size = struct.unpack("!H", self.file.read(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self.file.read(8))[0]
            return head[0] & 15, self.file.read(size)
        except ConnectionError:
            return None

    def hear(self, kind):
        """The next message of this kind; others in between are skipped."""
        while True:
            got = self.read()
            assert got is not None and got[0] != 8, f"closed while waiting for {kind}: {got}"
            if got[0] == 1:
                told = json.loads(got[1])
                if told["MessageType"] == kind:
                    return told

    def close(self):
        self.file.close()
        self.raw.close()
