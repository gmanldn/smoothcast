"""A journey room in its own process, so a browser test can restart the service for real (#8352).

``RestartRoom`` starts this file as a program. Killing it does what an update does to a phone:
open connections drop, the port refuses connections, and the next process knows no session.
The room is the one the other journeys use (``browser_journeys.Room``); the updater is a fake,
and no TV, network or personal setting is touched.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CHANGES = ("none", "audio", "video", "shared")  # which markup the new version changes; Live and Find are shared


class RestartRoom:
    """Drives the room process. ``origin`` stays the same over a restart, as on a real computer."""

    def __init__(self, home: Path, *, host: bool) -> None:
        self.app = SimpleNamespace(receiver="Living room TV (test)")
        self._home, self._host, self._port, self._process = home, host, 0, None
        self.start("none")
        self.origin = f"http://127.0.0.1:{self._port}"

    def start(self, change: str) -> None:
        assert self._process is None and change in CHANGES
        env = {**os.environ, "HOME": str(self._home), "XDG_CONFIG_HOME": str(self._home / "config"),
               "XDG_CACHE_HOME": str(self._home / "cache"), "XDG_STATE_HOME": str(self._home / "state"),
               "PYTHONPATH": os.pathsep.join(str(ROOT / part) for part in ("src", "setup", "tests"))}
        self._process = subprocess.Popen(
            [sys.executable, __file__, str(self._port), change, "host" if self._host else "guest"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        self._port = self._read()["port"]

    def _read(self) -> dict:
        line = self._process.stdout.readline()
        assert line, "the room process ended"
        return json.loads(line)

    def ask(self, **request) -> dict:
        self._process.stdin.write(json.dumps(request) + "\n")
        self._process.stdin.flush()
        return self._read()

    def actions(self) -> list[str]:
        """Commands this process carried out: the playback and queue ones a person asked for."""
        return self.ask(op="actions")["actions"]

    def leave_for_update(self, snapshot: dict) -> None:
        """End the way the installed service does for an update: announce, close the room, exit."""
        self.ask(op="leave", snapshot=snapshot)
        self._process.wait(10)
        self.kill()

    def kill(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.kill()
            process.wait(10)
            process.stdin.close()
            process.stdout.close()


def _serve(port: int, change: str, host: bool) -> None:
    import config_persistence
    import portal
    import portal_audio_panel
    import portal_network_panel
    import portal_video_panel
    from browser_journeys import Room

    config_persistence.load_config = lambda: {}
    panel = {"audio": portal_audio_panel, "video": portal_video_panel, "shared": portal_network_panel}.get(change)
    if panel is not None:
        markup = panel.panel_html()
        assert "</section>" in markup, f"{change} would not change"
        panel.panel_html = lambda: markup.replace("</section>", "<p>New in this version</p></section>", 1)
    server = portal._PortalHTTPServer
    portal._PortalHTTPServer = lambda address, *rest, **kw: server((address[0], port), *rest, **kw)
    room = Room(["/media/First film.mp4", "/media/Second film.mp4"])
    room.app.now_playing, room.app.state = room.app.queue[0], "PLAYING"  # casting goes on over an update
    room.server.is_host_client = lambda client: host
    update = {"state": "current", "can_update": False, "message": "SmoothCast is up to date"}
    room.server.update_runner = SimpleNamespace(snapshot=lambda: dict(update), check=lambda: None)
    print(json.dumps({"port": room.port}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        if request["op"] == "leave":
            update.clear()
            update.update(request["snapshot"])
            room.server.stopping.set()
            room.server.shutdown()
            print("{}", flush=True)
            time.sleep(0.5)  # the installed service still stops its other parts here
            os._exit(75)
        print(json.dumps({"actions": [a for a in room.app.actions if a in ("play_pause", "stop")]}), flush=True)


if __name__ == "__main__":
    _serve(int(sys.argv[1]), sys.argv[2], sys.argv[3] == "host")
