"""A small real library for the TV app tests: generated clips on disk, the real index, the real listener."""
import http.client
import json
import shutil
import subprocess
from pathlib import Path

import tv_apps
from library_folders import LibraryFolder
from library_index_v2 import LibraryIndexer

PIN = "482915"


def make_clip(path, *more):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=5:d=4", "-f", "lavfi",
                    "-i", "sine=d=4", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", *more,
                    str(path)], check=True, timeout=60)
    return path


def make_song(path, **tags):
    words = [part for name, value in tags.items() for part in ("-metadata", f"{name}={value}")]
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=2", *words, str(path)],
                   check=True, timeout=60)


def make_picture(path, size="60x90", colour="teal"):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s={size}", "-frames:v", "1",
                    str(path)], check=True, timeout=60)


def copy_clips(clip, root, names):
    """The same clip under many names; an ignored box at the end makes each file its own film."""
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(clip, target)
        with target.open("ab") as file:
            mark = name.encode()
            file.write((8 + len(mark)).to_bytes(4, "big") + b"free" + mark)


def indexed(state, *folders):
    index = LibraryIndexer(Path(state) / "index.sqlite3")
    index.set_folders(list(folders))
    index.scan_all()
    return index


class Shelf:
    """A signed-in app (``get``, ``post``, ``delete``) and the service it talks to."""

    def __init__(self, state, *folders, pin=True, index=None):
        self.index = index or indexed(state, *folders)
        self.service = tv_apps.TvApps(("127.0.0.1", 0), Path(state), lambda: self.index,
                                      check_pin=lambda _client, given: given == PIN, pin_required=lambda: pin,
                                      room_name=lambda: "Den")
        self.service.start()
        self.token = self.user = ""

    def close(self):
        self.service.close()

    def call(self, method, path, body=None, *, token=None, headers=None):
        link = http.client.HTTPConnection("127.0.0.1", self.service.port, timeout=20)
        token = self.token if token is None else token
        try:
            link.request(method, path.replace("{u}", self.user), None if body is None else json.dumps(body), {
                "Authorization": 'MediaBrowser Client="Test", Device="Den TV", DeviceId="tv-1", Version="1"'
                                 + (f', Token="{token}"' if token else ""), **(headers or {})})
            answer = link.getresponse()
            data = answer.read()
            return answer.status, dict(answer.getheaders()), data
        finally:
            link.close()

    def json(self, method, path, body=None, *, expect=200):
        status, _, data = self.call(method, path, body)
        assert status == expect, (path, status, data[:200])
        return json.loads(data) if data else None

    def get(self, path, **more):
        return self.json("GET", path, **more)

    def sign_in(self, name="Ana"):
        told = self.json("POST", "/Users/AuthenticateByName", {"Username": name, "Pw": PIN})
        self.token, self.user = told["AccessToken"], told["User"]["Id"]
        return told

    def names(self, path):
        told = self.get(path)
        return [row["Name"] for row in (told["Items"] if isinstance(told, dict) else told)]

    def find(self, name):
        return next(i for i in self.service.library.items() if i.name == name)


def folder(ident, path, *, shared=True):
    return LibraryFolder(ident, str(path), ident.title(), shared=shared)
