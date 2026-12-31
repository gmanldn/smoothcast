"""A film from the home's media server on a Cast TV: a real daemon and a made-up TV, both on loopback (#493)."""
from __future__ import annotations

import http.client
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import headless_e2e as e2e  # noqa: E402
import media_tools  # noqa: E402
from fakecast.receiver import FakeCastReceiver  # noqa: E402
from media_servers_fake import PASSWORD, FakeServer, until  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("headless_http_journey"),
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")]
SECONDS, PLACE = 734, 300                       # as long as the recorded answers say; watched so far elsewhere
TOKEN = "recorded-token-1"


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    folder = tmp_path_factory.mktemp("film")
    ffmpeg = [media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-y"]
    subprocess.run([*ffmpeg, "-f", "lavfi", "-i", "testsrc=s=320x180:r=25:d=10", "-f", "lavfi", "-i", "sine=d=10",
                    "-c:v", "libx264", "-g", "25", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
                    str(folder / "part.mov")], check=True, timeout=60)
    subprocess.run([*ffmpeg, "-stream_loop", "-1", "-i", str(folder / "part.mov"), "-c", "copy", "-t", str(SECONDS),
                    str(folder / "film.mov")], check=True, timeout=60)
    return (folder / "film.mov").read_bytes()


class Home:
    """The room, its TV and the home's media server, with one of the server's films in Up Next."""

    def __init__(self, sandbox, proc, tv, server):
        self.sandbox, self.proc, self.tv, self.server = sandbox, proc, tv, server
        self.room = e2e.PortalClient(sandbox.portal_port)

    def queue(self):
        status, said, _ = self.room.request("POST", "/api/settings/servers", {
            "op": "add", "address": self.server.address, "name": "host", "password": PASSWORD})
        assert status == 200, said
        ident = said["servers"][0]["id"]
        status, said, _ = self.room.request("POST", "/api/servers/queue", {"server": ident, "film": self.server.film})
        assert status == 200, said
        return self.room.queue_ids()[-1]

    def state(self):
        time.sleep(0.25)                        # the room paces reads at four a second
        return self.room.state()

    def why(self):
        return e2e.describe_failure(self.sandbox, self.proc, self.tv)

    def wait(self, check, seconds=60):
        try:
            return until(lambda: check(self.state()), seconds)
        except AssertionError:
            raise AssertionError(self.why()) from None

    def loads(self):
        return [data for _namespace, data in list(self.tv.calls) if data.get("type") == "LOAD"]

    def converter(self):
        """The command line of the FFmpeg that makes the TV's picture."""
        for line in e2e.live_processes(self.sandbox.root):
            try:
                command = Path(f"/proc/{line.split()[0]}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
            except OSError:
                continue
            if "-readrate" in command:
                return command
        return None


@pytest.fixture
def home(film):
    sandbox, server = e2e.Sandbox(), FakeServer()
    server.bytes = film
    server.said = {**server.said, "film": {**server.said["film"], "Items": [
        {**row, "UserData": {**row["UserData"], "PlaybackPositionTicks": PLACE * 10**7}}
        for row in server.said["film"]["Items"]]}}
    tv = FakeCastReceiver(port=0)
    tv.follow_live, tv.fetch_timeout = True, 10.0
    tv.start()
    proc = sandbox.start_service(tv.port)
    try:
        assert e2e.wait_for_socket(sandbox, proc), e2e.stop_process(proc)
        made = Home(sandbox, proc, tv, server)
        made.room.login()
        yield made
    finally:
        e2e.stop_process(proc)
        tv.stop()
        server.close()
        sandbox.close()


def test_a_tv_plays_it_from_the_servers_place_and_tells_the_server(home):
    item = home.queue()
    home.room.play_queue_item(item)
    now = home.wait(lambda state: state["state"] == "PLAYING" and state["position"] >= PLACE and state)
    assert now["position"] < PLACE + 60 and now["duration"] == pytest.approx(SECONDS, abs=2), now
    assert "Tears of Steel" in now["title"] and len(home.loads()) == 1
    command = home.converter()
    address = next(word for word in command if re.fullmatch(r"http://127\.0\.0\.1:\d+/[\w-]{20,}", word))
    assert TOKEN not in " ".join(command) and home.server.address not in " ".join(command)
    until(lambda: [said for said in home.server.heard() if said[0] == "Progress"], 40)      # after ten seconds of it
    assert all(PLACE <= seconds <= PLACE + 60 for event, seconds, _paused in home.server.heard())

    home.room.action("seek", value=600)        # one more start of the converter, the same viewing
    home.wait(lambda state: state["state"] == "PLAYING" and state["position"] >= 600)
    until(lambda: any(seconds >= 600 for _event, seconds, _paused in home.server.heard()), 40)
    home.room.action("stop")
    until(lambda: home.server.heard()[-1][0] == "Stopped", 20)
    assert home.server.heard()[-1][1] >= 600
    assert [event for event, _seconds, _paused in home.server.heard()].count("Playing") == 1

    home.wait(lambda _state: home.converter() is None, 20)
    host, _, path = address.removeprefix("http://").partition("/")
    conn = http.client.HTTPConnection(host, timeout=5)
    conn.request("HEAD", "/" + path)
    assert conn.getresponse().status == 404     # nothing is left at the address FFmpeg read
    conn.close()
    log = "".join(path.read_text("utf-8", "replace") for path in home.sandbox.root.rglob("*.log"))
    assert TOKEN not in log and address not in log


def test_a_server_that_goes_away_ends_the_play_in_plain_words(home):
    home.room.play_queue_item(home.queue())
    home.wait(lambda state: state["state"] == "PLAYING" and state["position"] >= PLACE)
    home.server.switch(False)
    now = home.wait(lambda state: state["last_error"] and state, 60)
    assert "media server stopped answering" in now["last_error"]
    home.wait(lambda state: state["state"] == "IDLE" and home.converter() is None, 20)


@pytest.mark.parametrize("key", ["music_autogain", "auto_crop", "auto_deinterlace"])
def test_what_needs_the_file_is_refused_before_the_tv_hears_of_it(home, key):
    item = home.queue()
    home.room.set_setting(key, True)
    status, said, _ = home.room.request("POST", "/api/action", {
        "action": "queue_play", "id": item, "cast_target": home.room.device_target(wait=30)})
    assert status == 409 and "switch them off" in said["error"] and "room screen" in said["error"], (status, said)
    assert home.loads() == []
