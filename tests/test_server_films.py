"""A film from the home's own Jellyfin, Emby or Plex server, played on SmoothCast's own screens (#493)."""
import http.client
import json
import logging
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import cast_path
import growing_file
import growing_http
import headless_owner
import headless_portal
import headless_state
import media_index
import media_servers
import media_tools
import portal_commands
import portal_host_folders
import portal_host_playback
import portal_media
import portal_screen_lyrics
import portal_screens
import queue_metadata
import room_checkpoint
import room_policy
import server_film_play
import server_films
import streamer
import task_runtime
import tv_apps_room
from media_servers_fake import server_of, until

TOKEN = "recorded-token-1"
CAPS = ["video/mp4"]
LENGTH = 734.0                                  # Tears of Steel, in the recorded answers
SRT = b"1\n00:00:02,000 --> 00:00:04,000\n<i>First</i> 2 < 3\n\n2\n00:00:06,000 --> 00:00:08,000\nSecond\n\n"


class Room:
    """A real room without a TV; ``now`` is the clock its server reports go by."""

    def __init__(self, path):
        self.now, self.sent = 1000.0, []
        self.host = headless_portal.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={}, save=lambda _cfg: None)
        self.served = headless_portal.HostedPortal(self.host, ("127.0.0.1", 0), "246810", pin_required=False)
        self.server, self.runtime = self.served.server, task_runtime.Runtime()
        self.server.capability_policy_path = path / "policy.json"
        self.servers = self.server.media_servers = media_servers.MediaServers(
            path / "media-servers.json", runtime=self.runtime, clock=lambda: self.now)
        self.server.request_limiter = portal_commands.ParticipantRateLimiter(
            limits=dict.fromkeys(portal_commands.ParticipantRateLimiter.DEFAULT_LIMITS, (1000.0, 1000.0)))
        self.server.is_host_client = lambda _client: True
        self.owner = self._enter("Host")
        self.server.is_host_client = lambda _client: False
        self.guest = self._enter("Guest")

    def open(self, method, path, body=None, who=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.served.port, timeout=30)
        cookie, csrf = who or getattr(self, "guest", ("", ""))
        conn.request(method, path, None if body is None else json.dumps(body), {
            "Origin": f"http://127.0.0.1:{self.served.port}", "Content-Type": "application/json", "Cookie": cookie,
            "X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin", **headers})
        return conn, conn.getresponse()

    def get(self, path, **headers):
        conn, reply = self.open("GET", path, **headers)
        data = reply.read()
        conn.close()
        return reply, data

    def ask(self, path, body=None, who=None):
        conn, reply = self.open("GET" if body is None else "POST", path, body, who)
        raw = reply.read()
        conn.close()
        self.sent.append(raw)
        return reply.status, json.loads(raw)

    def _enter(self, name):
        conn, reply = self.open("POST", "/api/login", {"name": name, "pin": ""}, ("", ""))
        body = json.loads(reply.read())
        conn.close()
        return reply.getheader("Set-Cookie").split(";")[0], body["csrf"]

    def connect(self, fake):
        status, answer = self.ask("/api/settings/servers", {"op": "add", "address": fake.address, **fake.signing_in}, self.owner)
        assert status == 200
        return answer["servers"][0]["id"]

    def add(self, server, fake, **more):
        status, answer = self.ask("/api/servers/queue", {"server": server, "film": fake.film, **more})
        assert (status, answer["message"]) == (200, "Added to Up Next.")
        return self.queue()[-1]["id"]

    def queue(self):
        return self.ask("/api/status")[1]["state"]["queue"]

    def screen(self, name="Den", who=None):
        return Screen(self, name, who or self._enter(name))

    def close(self):
        self.served.close()
        self.runtime.shutdown()
        growing_http.shutdown()


class Screen:
    """What ``/screen`` does, without a browser."""

    def __init__(self, room, name, who):
        self.room, self.who = room, who
        self.id = room.ask("/api/screens", {"name": name, "capabilities": CAPS}, who)[1]["screen"]["id"]
        self.seq = 0

    def order(self, action, **body):
        status, answer = self.room.ask(f"/api/screens/{self.id}/command", {"action": action, **body})
        assert status == 202, answer
        order = self.room.ask(f"/api/screens/{self.id}/poll?since={self.seq}&wait=0", None, self.who)[1]["orders"][-1]
        self.seq = order["seq"]
        return order

    def says(self, state, position=0.0, after=2.0, **more):
        self.room.now += after
        self.room.ask(f"/api/screens/{self.id}/report", {
            "state": state, "position": position, "duration": LENGTH, "volume": 50, "play_seq": self.seq,
            "ack": self.seq, **more}, self.who)
        self.told = json.loads(self.room.sent[-1])
        return next(row for row in self.room.ask("/api/screens")[1]["screens"] if row["id"] == self.id)


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    path = tmp_path_factory.mktemp("film") / "film.mov"
    subprocess.run([media_tools.resolve_media_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=25:d=40,noise=alls=40:allf=t",
                    "-f", "lavfi", "-i", "sine=d=40", "-c:v", "libx264", "-g", "10", "-preset", "ultrafast", "-b:v", "1500k",
                    "-c:a", "aac", "-shortest", str(path)], check=True, timeout=60)
    return path.read_bytes()


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    made = Room(tmp_path)
    try:
        yield made
    finally:
        made.close()


@pytest.fixture(params=["jellyfin", "emby", "plex"])
def fake(request, film):
    made = server_of(request.param)
    made.bytes = film
    yield made
    made.close()


@pytest.fixture
def server(room, fake):
    return room.connect(fake)


def probe(data, tmp_path):
    path = tmp_path / "out.mp4"
    path.write_bytes(data)
    found = json.loads(subprocess.run([media_tools.resolve_media_tool("ffprobe"), "-v", "error", "-of", "json", "-show_format",
                                       "-show_streams", str(path)], check=True, capture_output=True, timeout=60).stdout)
    return {row["codec_type"]: row["codec_name"] for row in found["streams"]}, float(found["format"]["duration"])


# -- Up Next ---------------------------------------------------------------------------------------
def test_a_guest_adds_a_film_and_a_screen_gets_its_bytes(room, fake, server, film):
    item = room.add(server, fake)
    row, = room.queue()
    assert (row["title"], row["media_kind"], row["contributor"], round(row["duration"])) == (
        "Tears of Steel", "video", "Guest", 734)
    reply, data = room.get(f"/api/media/{item}")
    assert (reply.status, reply.getheader("Content-Type"), data) == (200, "video/mp4", film)
    reply, data = room.get(f"/api/media/{item}", Range="bytes=300000-300099")
    assert (reply.status, data) == (206, film[300000:300100])
    assert reply.getheader("Content-Range") == f"bytes 300000-300099/{len(film)}"
    assert room.get(f"/api/media/{item}", Range="bytes=-7")[1] == film[-7:]
    assert room.get(f"/api/media/{item}", Range=f"bytes={len(film)}-")[0].status == 416


def test_no_more_than_a_block_is_asked_of_the_server_at_a_time(room, fake, server, film):
    room.get(f"/api/media/{room.add(server, fake)}")
    asked = [tuple(int(n) for n in headers["Range"][6:].split("-")) for _m, path, _q, headers, _b in fake.asked
             if path == fake.film_path]
    assert len(film) > 2 * 256 * 1024 and max(last - first + 1 for first, last in asked) <= 256 * 1024


def test_the_same_film_is_queued_once(room, fake, server):
    room.add(server, fake)
    assert room.ask("/api/servers/queue", {"server": server, "film": fake.film})[1]["message"] == "Already in Up Next."
    assert len(room.queue()) == 1


@pytest.mark.parametrize("body", [{"film": "../../etc/passwd"}, {"film": "x" * 65}, {"film": 5}, {"server": "ffffffff"},
                                  {"start": 30}, {"start": True}])
def test_nothing_strange_is_queued(room, fake, server, body):
    status, _answer = room.ask("/api/servers/queue", {"server": server, "film": fake.film, **body})
    assert status in (400, 404) and room.queue() == []


def test_a_file_the_room_cannot_play_is_refused_with_what_to_do(room, fake, server, monkeypatch):
    monkeypatch.setitem(*fake.file, "iso")
    status, answer = room.ask("/api/servers/queue", {"server": server, "film": fake.film})
    assert status == 415 and ("Play on a TV app" in answer["error"] or "Plex app" in answer["error"]) and room.queue() == []


def test_the_film_is_still_in_up_next_after_a_restart(room, fake, server, tmp_path):
    room.add(server, fake)
    path, = room.host.queue
    checkpoint = tmp_path / "saved" / "room-checkpoint.json"
    checkpoint.parent.mkdir(mode=0o700)
    room_checkpoint.write_checkpoint(checkpoint, [path, str(tmp_path / "gone.mkv")],
                                    display_names=dict(room.host._portal_queue_display_names))
    saved = room_checkpoint.load_checkpoint(checkpoint)
    assert saved.items == (path,) and saved.unavailable == 1 and dict(saved.display_names)[path].startswith("Tears of Steel")
    assert TOKEN not in checkpoint.read_text() and fake.address not in checkpoint.read_text()


def test_a_restored_film_still_says_what_it_is_and_how_long(room, fake, server):
    room.add(server, fake)
    path, = room.host.queue
    room.host._portal_queue_provenance, room.host._portal_provisional_durations = {}, {}      # a restart keeps neither
    room.servers._here = None
    room.host._portal_invalidate_queue_status()
    room.host._publish_portal_status()
    row, = room.queue()
    assert (row["source_kind"], row["duration"]) == ("server", 0)
    order = room.screen().order("play", item=row["id"])
    assert round(order["duration"]) == 734


def test_the_item_is_no_file_for_anything_that_reads_files(room, fake, server):
    room.add(server, fake)
    path, = map(Path, room.host.queue)
    assert not path.exists() and not path.parent.parent.exists()
    with pytest.raises(portal_media.MediaError):
        portal_media.open_regular(path)


@pytest.mark.parametrize("name", ["aaaaaaaa/1.exe", "aaaaaaaa/1", "zz/1.mkv", "aaaaaaaa/b/1.mkv", "aaaaaaaa/../aaaaaaaa/1.mkv",
                                  "aaaaaaaa/a b.mkv"])
def test_only_an_item_the_room_made_counts_as_one(room, name):
    made = server_films.item("aaaaaaaa", "1", ".mkv")
    assert server_films.parts(made) == ("aaaaaaaa", "1")
    assert server_films.parts(str(Path(made).parents[1] / name)) is None
    assert server_films.parts("/films/server-films/aaaaaaaa/1.mkv") is None


# -- where it starts and how far it got ------------------------------------------------------------
def kept(fake, monkeypatch, seconds):
    row, key, second = fake.place
    monkeypatch.setitem(row, key, int(seconds * second))


def test_a_screen_starts_where_the_server_saw_it_stop(room, fake, server, monkeypatch):
    item, screen = room.add(server, fake), room.screen()
    kept(fake, monkeypatch, 300)                # watched elsewhere after it was queued
    assert screen.order("play", item=item)["start"] == 300
    assert screen.order("play", item=item, start=90)["start"] == 90


def test_from_the_start_is_meant_once(room, fake, server, monkeypatch):
    kept(fake, monkeypatch, 300)
    item, screen = room.add(server, fake, start=0), room.screen()
    assert screen.order("play", item=item)["start"] == 0
    assert screen.order("play", item=item)["start"] == 300


def playing(room, screen, item, start=300.0):
    """The screen plays it: orders, bytes, first report."""
    screen.order("play", item=item, start=start)
    room.get(f"/api/media/{item}", Range="bytes=0-9")
    screen.says("playing", start)


def test_a_look_is_not_a_viewing(room, fake, server):
    item, screen = room.add(server, fake), room.screen()
    playing(room, screen, item)
    screen.says("playing", 304, after=4)
    screen.order("stop")
    screen.says("idle")
    room.servers.films()                        # a later request has been answered, so an earlier one would be there
    assert fake.heard() == []


def test_the_place_goes_back_every_ten_seconds_and_at_pause_and_stop(room, fake, server):
    item, screen = room.add(server, fake), room.screen()
    playing(room, screen, item)
    for second in range(2, 26, 2):
        screen.says("playing", 300 + second)
        until(lambda: not room.servers.here._outbox)
    assert fake.heard() == [("Playing", 310.0, False), ("Progress", 310.0, False), ("Progress", 320.0, False)]
    screen.says("paused", 325)
    screen.says("paused", 325, after=30)
    until(lambda: fake.heard()[-1:] == [("Progress", 325.0, True)])
    screen.says("playing", 326)
    until(lambda: fake.heard()[-1:] == [("Progress", 326.0, False)])
    screen.says("playing", 328)
    screen.order("stop")
    screen.says("idle")
    until(lambda: fake.heard()[-1:] == [("Stopped", 328.0, False)])
    assert len(fake.heard()) == 6
    assert len(fake.plays()) == 1


def test_the_end_is_told_once_and_the_server_decides_what_played_means(room, fake, server):
    item, screen = room.add(server, fake), room.screen()
    playing(room, screen, item, 700.0)
    screen.says("playing", 712, after=12)
    until(lambda: len(fake.heard()) == 2)       # the end would replace a place that is still waiting to go
    for _ in range(3):
        assert screen.says("ended", 733.9)["state"] == "ended"
    until(lambda: ("Stopped", 734.2, False) in fake.heard())
    assert [event for event, _at, _paused in fake.heard()] == ["Playing", "Progress", "Stopped"]


def test_with_two_screens_the_one_started_last_says_how_far(room, fake, server):
    item, den, hall = room.add(server, fake), room.screen("Den"), room.screen("Hall")
    playing(room, den, item, 100.0)
    den.says("playing", 112, after=12)
    playing(room, hall, item, 500.0)
    for second in (12, 24):
        den.says("playing", 112 + second, after=6)
        hall.says("playing", 500 + second, after=6)
        until(lambda at=500.0 + second: fake.heard()[-1:] == [("Progress", at, False)])   # one not sent yet gives way to the next
    assert [at for _event, at, _paused in fake.heard()] == [112.0, 112.0, 512.0, 512.0, 524.0]
    hall.order("stop")
    hall.says("idle")
    den.says("playing", 150, after=12)          # it plays on, and speaks for the film again
    until(lambda: fake.heard()[-1:] == [("Progress", 150.0, False)])


def test_a_server_that_is_off_holds_up_nobody_and_is_told_afresh(room, fake, server):
    item, screen = room.add(server, fake), room.screen()
    playing(room, screen, item)
    fake.switch(on=False)
    screen.says("playing", 312, after=12)
    until(lambda: not room.servers.here._outbox)
    assert screen.says("playing", 314)["state"] == "playing"
    fake.switch(on=True)
    fake.asked.clear()
    screen.says("playing", 340, after=26)
    until(lambda: fake.heard() == [("Playing", 340.0, False), ("Progress", 340.0, False)])


def test_reading_bytes_or_words_writes_no_position(room, fake, server):
    item = room.add(server, fake)
    room.get(f"/api/media/{item}")
    room.get(f"/api/media/{item}?subtitles=list")
    assert fake.heard() == []


# -- on the phone or computer itself ---------------------------------------------------------------
def test_a_phone_opens_the_film_itself_from_where_the_server_saw_it_stop(room, fake, server, film, monkeypatch):
    item = room.add(server, fake)
    kept(fake, monkeypatch, 300)
    _reply, raw = room.get(f"/api/media/{item}?preview=1")
    told = json.loads(raw)
    assert (told["mime"], told["start"]) == ("video/mp4", 300)
    reply, data = room.get(f"/api/media/{item}?preview=1&generation={told['generation']}", Range="bytes=5-9")
    assert (reply.status, data) == (206, film[5:10])
    assert room.get(f"/api/media/{item}?preview=1&generation={'0' * 64}")[0].status == 409


@pytest.mark.parametrize("more", ["prepare=1", "tracks=1&generation=" + "0" * 64, "rendition=" + "0" * 64 + "&generation=" + "0" * 64])
def test_nothing_is_prepared_for_a_phone_that_cannot_open_it(room, fake, server, more):
    item = room.add(server, fake)
    reply, raw = room.get(f"/api/media/{item}?preview=1&{more}", **{"X-CSRF-Token": room.guest[1]})
    assert reply.status == 415 and "Play it on a screen" in json.loads(raw)["error"]


def test_a_phone_is_told_so_when_the_file_is_not_for_browsers(room, fake, server, monkeypatch):
    monkeypatch.setitem(*fake.file, "avi")
    reply, raw = room.get(f"/api/media/{room.add(server, fake)}?preview=1")
    assert reply.status == 415 and "Play it on a screen" in json.loads(raw)["error"]


def here(room, item, state, position, after=0.0, play=7):
    room.now += after
    status, answer = room.ask("/api/servers/progress", {"item": item, "play": play, "state": state, "position": position})
    assert status == 200
    return answer["lost"]


def test_a_phone_says_how_far_it_is_like_a_screen_does(room, fake, server):
    item = room.add(server, fake)
    here(room, item, "playing", 40, after=20)   # it never asked for a byte
    room.get(f"/api/media/{item}?preview=1")
    here(room, item, "playing", 100)
    here(room, item, "playing", 105, after=5)
    here(room, item, "playing", 110, after=5)
    until(lambda: len(fake.heard()) == 2)
    here(room, item, "idle", 113, after=3)
    until(lambda: len(fake.heard()) == 3)
    assert fake.heard() == [("Playing", 110.0, False), ("Progress", 110.0, False), ("Stopped", 110.0, False)]


@pytest.mark.parametrize("body", [{"play": 0}, {"play": "7"}, {"state": "gone"}, {"position": -1}, {"position": True}, {"item": 3},
                                  {"position": float("nan")}])
def test_a_strange_position_is_refused(room, fake, server, body):
    status, _answer = room.ask("/api/servers/progress", {"item": room.add(server, fake), "play": 7, "state": "playing",
                                                         "position": 5, **body})
    assert status == 400 and fake.heard() == []


def test_a_phone_hears_that_the_server_went_away(room, fake, server, monkeypatch):
    monkeypatch.setattr(server_film_play, "READ", 0.3)
    item = room.add(server, fake)
    generation = json.loads(room.get(f"/api/media/{item}?preview=1")[1])["generation"]
    assert here(room, item, "error", 5) == ""
    fake.switch(on=False)
    with pytest.raises(http.client.IncompleteRead):
        room.get(f"/api/media/{item}?preview=1&generation={generation}")
    assert "media server stopped answering" in here(room, item, "error", 5, play=8)


# -- a server that goes away -----------------------------------------------------------------------
def test_an_end_far_too_early_is_a_lost_server_and_nothing_else_starts(room, fake, server, tmp_path):
    item, screen = room.add(server, fake), room.screen()
    room.host._enqueue([str(tmp_path / "Next.mkv")])
    screen.order("play", item=item, start=100, follow=True)
    room.get(f"/api/media/{item}", Range="bytes=0-9")
    screen.says("playing", 100)
    screen.says("playing", 112, after=12)
    assert screen.told["lost"] == ""
    said = screen.says("ended", 120)
    assert said["state"] == "error" and "media server stopped answering" in said["error"] and said["item"] == item
    until(lambda: fake.heard()[-1:] == [("Stopped", 112.0, False)])


def test_a_server_that_is_off_gives_a_sentence_not_a_film(room, fake, server, monkeypatch):
    monkeypatch.setattr(server_film_play, "READ", 0.3)
    item, screen = room.add(server, fake), room.screen()
    screen.order("play", item=item, start=5)
    fake.switch(on=False)
    reply, data = room.get(f"/api/media/{item}")
    assert reply.status == 503 and "not answering" in json.loads(data)["error"]
    assert "media server stopped answering" in screen.says("error")["error"]
    assert screen.told["lost"] == server_film_play.LOST     # so the screen can say it too
    fake.switch(on=True)
    assert room.get(f"/api/media/{item}", Range="bytes=0-9")[0].status == 206


def test_direct_play_cut_short_is_a_fault_not_an_end(room, fake, server, film, monkeypatch):
    monkeypatch.setattr(server_film_play, "READ", 0.3)
    item, sent = room.add(server, fake), []

    def odd(handler):
        if handler.path.partition("?")[0] == fake.film_path:
            sent.append(handler.path)
            if len(sent) > 2:
                handler.connection.shutdown(2)
                return True
        return False
    fake.odd = odd
    conn, reply = room.open("GET", f"/api/media/{item}")
    with pytest.raises(http.client.IncompleteRead) as cut:
        reply.read()
    conn.close()
    assert cut.value.partial == film[:len(cut.value.partial)] and int(reply.getheader("Content-Length")) == len(film)


def test_a_removed_server_gives_no_more_of_its_films(room, fake, server):
    item = room.add(server, fake)
    assert room.get(f"/api/media/{item}", Range="bytes=0-9")[0].status == 206
    room.ask("/api/settings/servers", {"op": "remove", "server": server}, room.owner)
    reply, data = room.get(f"/api/media/{item}", Range="bytes=600000-600009")
    assert reply.status == 404 and "not connected" in json.loads(data)["error"]
    screen = room.screen()
    assert screen.order("play", item=item)["start"] == 0


@pytest.mark.parametrize("answer", ["whole", "elsewhere", "short"])
def test_only_the_bytes_that_were_asked_for_are_taken(room, fake, server, film, answer):
    item = room.add(server, fake)

    def odd(handler):
        if not handler.path.partition("?")[0] == fake.film_path:
            return False
        reply = {"whole": (200, film, {}), "elsewhere": (206, film[5:6], {"Content-Range": f"bytes 5-5/{len(film)}"}),
                 "short": (206, b"", {"Content-Range": f"bytes 0-0/{len(film)}"})}[answer]
        handler.reply(reply[0], reply[1], **reply[2])
        return True
    fake.odd = odd
    assert room.get(f"/api/media/{item}")[0].status == 503


# -- conversion ------------------------------------------------------------------------------------
@pytest.fixture
def started(monkeypatch):
    """The commands of the conversions, and their processes."""
    made = []
    launch = subprocess.Popen

    def popen(command, **options):
        proc = launch(command, **options)
        if "pipe:1" in command:
            made.append((command, proc))
        return proc
    monkeypatch.setitem(portal_media.serve_transcode.__kwdefaults__, "popen", popen)
    return made


def test_a_conversion_reads_the_film_from_a_hidden_address_that_ends_with_it(room, fake, server, started, tmp_path):
    item = room.add(server, fake)
    reply, data = room.get(f"/api/media/{item}?mode=transcode")
    streams, length = probe(data, tmp_path)
    assert reply.status == 200 and streams == {"video": "h264", "audio": "aac"} and 39 < length < 41
    (command, proc), = started
    url = command[command.index("-i") + 1]
    assert url.startswith("http://127.0.0.1:") and len(url.rpartition("/")[2]) >= 32
    assert TOKEN not in " ".join(command) and fake.address not in " ".join(command)
    host, _, secret = url.removeprefix("http://").partition("/")
    conn = http.client.HTTPConnection(host, timeout=5)
    conn.request("GET", "/" + secret)
    assert conn.getresponse().status == 404 and proc.poll() is not None
    conn.close()


def test_a_conversion_starts_in_the_middle(room, fake, server, started, tmp_path):
    item = room.add(server, fake)
    _reply, data = room.get(f"/api/media/{item}?mode=transcode&start=12")
    assert 27 < probe(data, tmp_path)[1] < 29


def test_the_conversion_stops_when_the_screen_leaves(room, fake, server, started):
    item = room.add(server, fake)
    conn, reply = room.open("GET", f"/api/media/{item}?mode=transcode")
    assert reply.read(1000)
    reply.close()
    conn.close()
    assert until(lambda: started[0][1].poll()) < 0     # killed, not finished
    until(lambda: not room.servers.here._feeds or all(not feed.users for feed in room.servers.here._feeds.values()))


def test_a_conversion_whose_server_is_lost_does_not_look_finished(room, fake, server, started, monkeypatch):
    monkeypatch.setattr(server_film_play, "READ", 0.3)
    item, served = room.add(server, fake), []

    def odd(handler):
        if handler.path.partition("?")[0] == fake.film_path:
            served.append(1)
            if len(served) > 4:
                handler.connection.shutdown(2)
                return True
        return False
    fake.odd = odd
    screen = room.screen()
    screen.order("play", item=item, follow=True)

    def converted():
        conn, reply = room.open("GET", f"/api/media/{item}?mode=transcode", who=screen.who)
        reply.read()
        conn.close()
        return reply.status
    assert converted() == 200
    shown = screen.says("ended", 4)
    assert (screen.told["again"], screen.told["lost"], shown["state"], shown["item"]) == (media_servers.REST + 1, "", "buffering", item)
    fake.switch(on=False)                       # the screen tried again, and the server is still away
    assert converted() in (502, 503)
    assert "media server stopped answering" in screen.says("error", 4)["error"]
    assert (screen.told["again"], screen.told["lost"]) == (0, server_film_play.LOST)


def test_a_film_played_as_it_is_goes_on_by_conversion_when_its_server_comes_back(room, fake, server, monkeypatch):
    monkeypatch.setattr(server_film_play, "READ", 0.3)
    item, screen = room.add(server, fake), room.screen()
    screen.order("play", item=item, follow=True)
    screen.says("playing", 100)
    fake.switch(on=False)
    assert room.get(f"/api/media/{item}?mode=transcode&start=100", Cookie=screen.who[0])[0].status == 503
    shown = screen.says("error", 100, tries=True)           # the page has played it and can still try
    assert (screen.told["again"], screen.told["lost"], shown["state"]) == (media_servers.REST + 1, "", "buffering")
    shown = screen.says("error", 100, tries=False)
    assert (screen.told["again"], screen.told["lost"], shown["error"]) == (0, server_film_play.LOST, server_film_play.LOST)


def test_a_film_that_is_really_a_playlist_leads_ffmpeg_nowhere(room, fake, server):
    fake.bytes = b"#EXTM3U\n#EXT-X-TARGETDURATION:9\n#EXTINF:9,\nhttp://" + fake.address.encode() + b"/elsewhere\n" + b" " * 9000
    item = room.add(server, fake)
    assert room.get(f"/api/media/{item}?mode=transcode")[0].status == 502
    assert not [path for _m, path, *_rest in fake.asked if path == "/elsewhere"]


# -- subtitles -------------------------------------------------------------------------------------
def words(room, item, **query):
    def answer():
        reply, data = room.get(f"/api/media/{item}?" + "&".join(f"{k}={v}" for k, v in query.items()))
        return reply.status != 202 and (reply.status, json.loads(data))
    return until(answer)


def test_the_servers_subtitles_are_offered_and_shown(room, fake, server):
    item = room.add(server, fake)
    status, listed = words(room, item, subtitles="list")
    assert status == 200 and [row["label"] for row in listed["tracks"]] == ["German", "English", "Spanish", "French", "Hebrew"]
    assert {(row["kind"], row["beside"]) for row in listed["tracks"]} == {("words", False)}
    english = next(row for row in listed["tracks"] if row["label"] == "English")
    fake.words[int(english["id"][2:])] = SRT
    status, shown = words(room, item, subtitles=english["id"])
    assert status == 200 and shown["cues"][1][:3] == [6.0, 8.0, "Second"] and "<i>First</i>" in shown["cues"][0][2]
    assert words(room, item, subtitles=english["id"], **{"as": "vtt"})[1]["text"].startswith("WEBVTT")
    assert words(room, item, subtitles="in99")[0] == 404
    assert words(room, item, subtitles=listed["tracks"][0]["id"])[0] == 404      # the server has no such words


# -- who may, and what is never told ---------------------------------------------------------------
@pytest.mark.parametrize("codec, sent", [
    ("vtt", b"WEBVTT\n\n00:02.000 --> 00:04.000\nFirst\n"),
    ("ass", b"[Events]\nFormat: Layer, Start, End, Style, Text\nDialogue: 0,0:00:02.00,0:00:04.00,Default,{\\an8}First\n")])
def test_plex_sends_a_subtitle_file_as_it_lies_there(room, film, monkeypatch, codec, sent):
    plex = server_of("plex")
    plex.bytes = film
    try:
        track = next(stream for stream in plex.file[0]["Stream"] if stream["streamType"] == 3)
        monkeypatch.setitem(track, "codec", codec)
        inside = next(stream for stream in plex.file[0]["Stream"] if stream["streamType"] == 3 and stream is not track)
        monkeypatch.delitem(inside, "key")      # one inside the film, which it hands to nobody
        plex.words[track["id"]] = sent
        item = room.add(room.connect(plex), plex)
        rows = words(room, item, subtitles="list")
        assert f"in{track['id']}" in str(rows) and f"in{inside['id']}" not in str(rows)
        assert "First" in str(words(room, item, subtitles=f"in{track['id']}"))
    finally:
        plex.close()


def test_guests_who_may_only_look_browse_but_neither_add_nor_play(room, fake, server):
    item = room.add(server, fake)
    screen = room.screen()
    room_policy.save(room.server.capability_policy_path, "view_only")
    assert room.ask("/api/servers/films", {"q": "tears"})[1]["servers"][0]["films"]
    assert room.ask("/api/servers/players", {"server": server})[0] == 200
    refused = {
        "add": room.ask("/api/servers/queue", {"server": server, "film": fake.film})[0],
        "play on an app": room.ask("/api/servers/play", {"server": server, "film": fake.film, "player": fake.app})[0],
        "play on a screen": room.ask(f"/api/screens/{screen.id}/command", {"action": "play", "item": item})[0],
        "bytes": room.get(f"/api/media/{item}")[0].status,
        "converted": room.get(f"/api/media/{item}?mode=transcode")[0].status,
        "here": room.get(f"/api/media/{item}?preview=1")[0].status,
        "how far": room.ask("/api/servers/progress", {"item": item, "play": 1, "state": "playing", "position": 1})[0],
        "words": room.get(f"/api/media/{item}?subtitles=list")[0].status}
    assert refused == dict.fromkeys(refused, 403)
    assert room.ask("/api/servers/queue", {"server": server, "film": fake.film}, room.owner)[0] == 200
    assert not [path for _m, path, *_rest in fake.asked if path.startswith(fake.ROOM_READS)]


def test_the_sign_in_and_the_address_stay_in_the_room(room, fake, server, caplog, started, tmp_path):
    caplog.set_level(logging.DEBUG)
    item, screen = room.add(server, fake), room.screen()
    playing(room, screen, item)
    screen.says("playing", 312, after=12)
    until(lambda: fake.heard())
    room.get(f"/api/media/{item}?mode=transcode")
    fake.switch(on=False)
    room.ask("/api/servers/queue", {"server": server, "film": fake.film})
    seen = b"".join(raw for raw in room.sent if b'"address"' not in raw).decode() + caplog.text
    secret = started[0][0][started[0][0].index("-i") + 1].rpartition("/")[2]
    for private in (TOKEN, fake.address, secret):
        assert private not in seen
    for folder, _folders, names in os.walk(tmp_path):
        for name in names:
            if name != "media-servers.json":
                assert TOKEN.encode() not in (Path(folder) / name).read_bytes()
    assert all(fake.token_of(headers) == TOKEN and TOKEN not in path + str(query)
               for _m, path, query, headers, _b in fake.asked if path.startswith((fake.ROOM_READS, fake.ROOM_TELLS)))


# -- everything else that meets such an item ----------------------------------------------------------
class Tv:
    """A receiver that takes anything it is given."""
    name = "Fake TV"

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("_") or name not in {"load", "pause", "resume", "stop", "seek", "set_volume"}:
            raise AttributeError(name)
        return lambda *said, **more: self.calls.append((name, *said)) or True


def test_a_tv_that_cannot_play_it_is_sent_nothing_and_the_guest_reads_why(room, fake, server, monkeypatch):
    item = room.add(server, fake)
    tv = room.host.owner._port = Tv()
    monkeypatch.setattr(room.host, "_portal_upload_target", lambda: {"target_id": "a" * 64})
    status, answer = room.ask("/api/action", {"action": "queue_play", "id": item, "cast_target": "a" * 64})
    assert status == 409 and "room screen" in answer["error"] and "server's own app" in answer["error"]
    assert tv.calls == [] and room.host.now_playing is None


def test_a_queue_that_reaches_it_by_itself_sends_the_tv_nothing(room, fake, server):
    room.add(server, fake)
    path, = room.host.queue
    owner = headless_owner.HeadlessOwner(port=(tv := Tv()))
    assert owner.handle("play", {"media": path})["accepted"] is False
    assert tv.calls == [] and "room screen" in owner.last_error


# -- on a Cast TV; tests/test_server_film_cast_end_to_end.py has a made-up TV and real conversion ------
class CastTv(Tv):
    """What a Cast TV's side of the room does with such a film, without a TV."""
    SERVER_FILMS = True

    def __init__(self):
        super().__init__()
        self.sources, self.load_refusal, self.at = [], "", ("PLAYING", 0.0)

    def bind_mesh_source(self, resolve):
        self.resolve = resolve

    def load(self, media, start=0.0):
        try:
            source = self.resolve(media)
        except streamer.StreamPreparationError as exc:
            self.load_refusal = str(exc)
            return False
        self.sources.append(source)
        self.at = ("PLAYING", start or source.resume_at)
        return True

    def reload_at_seek(self, _position):
        return True

    def playback_display(self, _media):
        return self.at[1], 1.0, self.at[0]


@pytest.fixture
def tv(room, monkeypatch):
    monkeypatch.setattr(server_film_play, "FOLLOW", 0.02)
    room.host.owner._port = made = CastTv()
    yield made
    room.host.owner.handle("stop", {})
    for source in made.sources:
        source.close()


def cast(room, tv):
    """Start it as the daemon does, where the room says "playing" while the TV is still being prepared."""
    room.host.owner._spawn = headless_owner.run_in_thread
    assert room.host.owner.handle("play", {"media": room.host.queue[0]})["accepted"]
    until(lambda: room.servers.here._plays)
    return tv.sources[-1]


def watched(room, tv, fake, after, at, state="PLAYING"):
    """The TV has gone on to *at*, and the room has looked."""
    told = len(fake.heard())
    tv.at = state, at
    room.now += after
    until(lambda: len(fake.heard()) > told)


def test_a_tv_starts_at_the_servers_place_and_tells_it_how_far(room, fake, server, tv, film, monkeypatch):
    kept(fake, monkeypatch, 300)
    room.add(server, fake)
    source = cast(room, tv)
    assert (source.resume_at, source.total, source.title[:14]) == (300, len(film), "Tears of Steel")
    assert source.read(5, 20) == film[5:25] and source.input_url().startswith("http://127.0.0.1:")
    watched(room, tv, fake, 11, 311)
    until(lambda: [said[0] for said in fake.heard()] == ["Playing", "Progress"])
    watched(room, tv, fake, 2, 313, "PAUSED")
    assert fake.heard()[-1:] == [("Progress", 313, True)]
    watched(room, tv, fake, 2, 313)             # playing again
    assert room.host.owner.handle("seek", {"position": 0})["accepted"]
    until(lambda: len(tv.sources) == 2 and not room.host.owner.loading())
    watched(room, tv, fake, 11, 11)
    room.host.owner.handle("stop", {})
    until(lambda: fake.heard()[-1][0] == "Stopped")
    assert [said[0] for said in fake.heard()].count("Playing") == 1


def test_a_tv_without_the_films_subtitles_says_where_they_can_be_seen(room, fake, server, tv):
    room.add(server, fake)
    fake.words[1] = SRT
    cast(room, tv)
    path, = room.host.queue
    assert room.servers.here.has_words(path)
    assert room.host._subtitle_info(path) == {"subtitle_info": {"state": "elsewhere", "text": server_films.NO_SUBTITLES}}
    assert room.host._subtitle_info(str(room.host.cfg)) == {}


def test_a_look_on_the_tv_writes_nothing(room, fake, server, tv):
    room.add(server, fake)
    cast(room, tv)
    room.host.owner.handle("stop", {})
    until(lambda: room.servers.here._tv is None)
    assert fake.heard() == []


def test_autoplay_reaches_a_film_added_later(room, fake, server, tv, tmp_path):
    own = tmp_path / "Own.mp4"
    own.write_bytes(b"x")
    tv.resolve = lambda _media: SimpleNamespace(resume_at=0.0, close=lambda: None)
    room.host._enqueue([str(own)])
    assert room.host.owner.handle("play", {"media": str(own)})["accepted"]
    room.add(server, fake)
    room.host.owner._port_ended(tv, str(own), room.host.owner._load_generation, True)
    assert len(tv.sources) == 2 and tv.sources[1].total == len(fake.bytes)


def test_a_restart_goes_on_with_it(room, fake, server, tv, tmp_path):
    room.add(server, fake)
    path, = room.host.queue
    saved = headless_state.QueueCheckpoint(room.host.owner, tmp_path / "cfg" / "room-checkpoint.json")
    saved._pending_resume = (path, 120.0, time.time())
    tv.external_info = lambda: {"app_id": "", "player_state": "UNKNOWN"}
    assert saved.resume_playback() is True and tv.at == ("PLAYING", 120.0)


def test_a_tv_is_told_in_words_when_the_server_went_away(room, fake, server, tv, monkeypatch):
    monkeypatch.setattr(server_film_play, "READ", 0.3)
    room.add(server, fake)
    room.host.owner.handle("play", {"media": room.host.queue[0]})
    said, source = [], tv.sources[0]
    source.on_lost = said.append
    fake.switch(False)
    for _ in range(2):
        with pytest.raises(growing_file.Stalled):
            source.read(0, 10)
    assert said == [server_film_play.LOST]


def test_a_server_that_is_off_or_removed_starts_nothing_on_the_tv(room, fake, server, tv, monkeypatch):
    monkeypatch.setattr(server_film_play, "READ", 0.3)
    room.add(server, fake)
    path, = room.host.queue
    fake.switch(False)
    assert room.host.owner.handle("play", {"media": path})["accepted"] is False
    assert "not answering" in room.host.owner.last_error or "did not answer" in room.host.owner.last_error
    fake.switch(True)
    assert room.ask("/api/settings/servers", {"op": "remove", "server": server}, room.owner)[0] == 200
    assert room.host.owner.handle("play", {"media": path})["accepted"] is False
    assert tv.sources == [] and room.host.owner.last_error


@pytest.mark.parametrize("change", ["file", "music_autogain", "auto_crop", "auto_deinterlace"])
def test_what_a_tv_cannot_be_sent_is_refused_before_it_hears_of_it(room, fake, server, tv, monkeypatch, change):
    if change == "file":
        monkeypatch.setitem(*fake.file, "avi")
    else:
        room.host.cfg[change] = True
    item = room.add(server, fake)
    monkeypatch.setattr(room.host, "_portal_upload_target", lambda: {"target_id": "a" * 64})
    status, answer = room.ask("/api/action", {"action": "queue_play", "id": item, "cast_target": "a" * 64})
    assert status == 409 and "room screen" in answer["error"]
    assert room.host.owner.handle("play", {"media": room.host.queue[0]})["accepted"] is False    # nor by itself
    assert "room screen" in room.host.owner.last_error and tv.sources == [] == tv.calls


def test_a_jellyfin_app_and_the_desktop_window_refuse_it_in_words(room, fake, server):
    room.add(server, fake)
    path, = map(Path, room.host.queue)
    with pytest.raises(portal_screens.ScreenError, match="room screen"):
        tv_apps_room.RoomApps.find(SimpleNamespace(), str(path), None)
    said = []
    window = SimpleNamespace(toast=lambda text, error=False: said.append(text))
    assert "room screen" in cast_path.CastPathMixin._cast_path(window, path) and len(said) == 1


def test_nothing_prepares_it_and_a_saved_playlist_leaves_it_out(room, fake, server, tmp_path, monkeypatch):
    room.add(server, fake)
    room.host._enqueue([str(tmp_path / "Own.mkv")])
    seen = []
    room.host._queue_crawler, room.host._crawl_last = SimpleNamespace(sync=lambda *said: seen.append(said)), None
    room.host._crawl_sync()
    room.host._queue_crawler = None
    assert seen == [((str(tmp_path / "Own.mkv"),), None)]
    monkeypatch.setattr(portal_host_folders, "resolve_allowed", lambda _folder: tmp_path)
    saved = tmp_path / portal_host_playback._save_playlist(room.host, "", "ours")
    assert "Own.mkv" in saved.read_text() and server_films.FOLDER not in saved.read_text()
    with pytest.raises(portal_host_playback.PlaybackChoiceError, match="media server"):
        portal_host_playback._save_playlist(SimpleNamespace(queue=[room.host.queue[0]]), "", "none")


def test_a_screen_that_asks_for_its_lyrics_is_told_there_are_none(room, fake, server):
    item, screen = room.add(server, fake), room.screen()
    playing(room, screen, item)
    fake.asked.clear()
    status, answer = room.ask(f"/api/screens/{screen.id}/lyrics?item={item}&play_seq={screen.seq}", None, screen.who)
    assert status == 200 and not answer.get("lines") and fake.asked == []


@pytest.mark.parametrize("op", ["start_full", "cues"])
def test_no_transcript_is_written_of_it(room, fake, server, op):
    item = room.add(server, fake)
    fake.asked.clear()
    status, answer = room.ask("/api/transcript", {"op": op, "film": item}, room.owner)
    assert status == 409 and "own subtitles" in answer["error"] and fake.asked == []


def test_nobody_can_fetch_or_share_it_as_a_file(room, fake, server):
    room.add(server, fake)
    path, = room.host.queue
    assert media_index.content_key(path) is None and queue_metadata.file_fingerprint(path) is None
    assert portal_screen_lyrics.local_lyrics(path) == {"state": "missing"}


def test_server_answers_during_decoder_retry_then_goes_away_again():
    from media_servers_http import ServerError

    def ask(first, count, seconds):
        if not available:
            raise ServerError("offline")
        return b"x" * count, 1024 * 1024

    said = []
    now = 0.0
    feed = server_film_play.Feed(1024 * 1024, ask, clock=lambda: now)
    source = server_film_play.CastSource(feed, "Film", 0, lambda: None)
    with source.starting_decoder(said.append):
        available = False
        with pytest.raises(growing_file.Stalled):
            source.read(0, 10)
        now += server_film_play.REST + 1
        available = True
        assert source.read(0, 10) == b"x" * 10
    assert said == []
    available = False
    for _ in range(2):
        with pytest.raises(growing_file.Stalled):
            source.read(feed.total - 10, 10)
    assert said == [server_film_play.LOST]
