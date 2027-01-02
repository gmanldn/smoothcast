"""Room screens over a private loopback listener: auth, media and playback flow."""
from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import portal_join
import portal_media
import portal_status
import portal_screen_lyrics
import portal_screens_http

PIN = "234567"
CAPS = ["video/mp4", "audio/mpeg", "audio/mp4"]


@pytest.fixture
def headless_screen_command(monkeypatch):
    monkeypatch.setattr(portal_media, "can_transcode", lambda: False)
    server = SimpleNamespace(clock=time.monotonic, _session_key=lambda token: "owner",
                             session_participant=lambda token: "participant",
                             room=SimpleNamespace(record=mock.Mock()), status_snapshot=None)
    portal_screens_http.attach(server)
    screen = server.screens.register("owner", "participant", "TV", CAPS)
    handler = SimpleNamespace(server=server, _authorized=lambda path, method, *, csrf=False: True,
                              _cookie_token=lambda: "paired", _body=lambda: {
                                  "action": "play", "item": "item999", "follow": True},
                              _send=mock.Mock(), _error=mock.Mock())

    def play():
        assert portal_screens_http.route(handler, "POST", f"/api/screens/{screen.id}/command")
        return server.screens.poll(screen.id, "owner", 0)["orders"]

    return server, handler, play


def test_play_with_authorised_meta_skips_the_full_status_dispatch(headless_screen_command):
    server, handler, play = headless_screen_command
    queue = [{"id": f"item{i}", "title": f"Title {i}", "duration": 17.0} for i in range(1000)]
    server.dispatch = mock.Mock(side_effect=lambda action, payload: {
        "media_path": {"path": "film.mp4", "title": "Resolved title", "duration": 21.0},
        "status": {"queue": queue},
    }[action])
    orders = play()
    server.dispatch.assert_called_once_with("media_path", {"id": "item999", "_portal_auth_key": "owner"})
    assert len(orders) == 1
    assert (orders[0]["title"], orders[0]["duration"], orders[0]["follow"]) == (
        "Resolved title", 21.0, True)
    handler._send.assert_called_once()
    assert handler._send.call_args.args[0] == 202


@pytest.mark.parametrize("cached", [False, True])
def test_play_with_incomplete_meta_falls_back_to_queue_metadata(headless_screen_command, cached):
    server, _, play = headless_screen_command
    status = {"queue": [{"id": "item999", "title": "Queue title", "duration": 42.0}]}
    if cached:
        server.status_snapshot = lambda: status
    server.dispatch = mock.Mock(side_effect=lambda action, payload: {
        "media_path": {"path": "film.mp4", "duration": 0},
        "status": status,
    }[action])
    order, = play()
    assert (order["title"], order["duration"]) == ("Queue title", 42.0)
    assert [call.args[0] for call in server.dispatch.call_args_list] == (
        ["media_path"] if cached else ["media_path", "status"])


def test_follow_uses_queue_order_and_resolves_the_next_item(headless_screen_command):
    server, handler, play = headless_screen_command
    server.dispatch = mock.Mock(return_value={
        "path": "film.mp4", "title": "First", "duration": 21.0})
    first, = play()
    screen_id = server.screens.snapshot()[0]["id"]
    server.dispatch.reset_mock()
    server.dispatch.side_effect = lambda action, payload: {
        "media_path": {"path": "next.mp4", "title": "Second", "duration": 19.0},
        "status": {"queue": [{"id": "item999"}, {"id": "next", "duration": 23.0},
                             {"id": "later", "duration": 15.0}]},
    }[action]
    handler._body = lambda: {"state": "ended", "play_seq": first["seq"]}
    assert portal_screens_http.route(handler, "POST", f"/api/screens/{screen_id}/report")
    next_order, = server.screens.poll(screen_id, "owner", first["seq"])["orders"]
    assert (next_order["item"], next_order["title"], next_order["duration"]) == (
        "next", "Second", 23.0)
    assert [call.args for call in server.dispatch.call_args_list] == [
        ("status", {}), ("media_path", {"id": "next", "_portal_auth_key": "owner"}),
    ]


@pytest.mark.parametrize("status", [403, 404])
def test_play_revalidates_a_cached_item_before_ordering(headless_screen_command, status):
    server, handler, play = headless_screen_command
    server.media_paths.put("item999", {"path": "film.mp4", "title": "Old title", "duration": 50.0})
    server.dispatch = mock.Mock(side_effect=portal.PortalRequestError(status, "Item unavailable"))
    assert play() == []
    server.dispatch.assert_called_once_with("media_path", {"id": "item999", "_portal_auth_key": "owner"})
    handler._error.assert_called_once_with(status, "Item unavailable")
    handler._send.assert_not_called()


class Rig:
    def __init__(self, tmp_path: Path, *, status_snapshot=None):
        self.tmp = tmp_path
        self.files: dict[str, Path] = {}
        self.queue: list[dict] = []
        self.calls: list[tuple] = []
        self.resolve_error: portal.PortalRequestError | None = None
        self.server = portal._PortalHTTPServer(
            ("127.0.0.1", 0), PIN, self.dispatch,
            status_snapshot=status_snapshot,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    # The fake GTK owner: status lists the queue, media_path resolves opaque IDs.
    def dispatch(self, action, payload):
        self.calls.append((action, payload))
        if action == "status":
            return {"title": "x", "state": "PLAYING", "queue": list(self.queue)}
        if action == "media_path":
            if self.resolve_error is not None:
                raise self.resolve_error
            path = self.files.get(payload["id"])
            if path is None:
                raise portal.PortalRequestError(404, "That queue item is no longer here")
            return {"path": str(path), "title": path.name, "duration": 12.0}
        return "accepted"

    def add(self, name: str, data: bytes = b"", ident: str | None = None) -> str:
        ident = ident or f"id{len(self.files):02d}"
        path = self.tmp / name
        path.write_bytes(data)
        self.files[ident] = path
        self.queue.append({"id": ident, "title": name, "duration": 12.0})
        return ident

    @property
    def host(self):
        return f"127.0.0.1:{self.port}"

    def request(self, method, path, body=None, *, cookie=None, csrf=None,
                headers=None, origin=True, host=None):
        hdrs = {"Host": host or self.host}
        if origin and method != "GET" and method != "HEAD":
            hdrs["Origin"] = f"http://{self.host}"
        if cookie:
            hdrs["Cookie"] = cookie
        if csrf is not None:
            hdrs["X-CSRF-Token"] = csrf
        raw = None
        if body is not None:
            raw = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        hdrs.update(headers or {})
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=raw, headers=hdrs)
            response = conn.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            conn.close()

    def login(self, name="Guest"):
        status, body, headers = self.request("POST", "/api/login",
                                             {"pin": PIN, "name": name})
        assert status == 200, body
        return headers["Set-Cookie"].split(";")[0], json.loads(body)["csrf"]

    def json(self, *args, **kwargs):
        status, body, _headers = self.request(*args, **kwargs)
        return status, json.loads(body)

    def register(self, cookie, csrf, name="Lounge TV", caps=None, claim=None):
        body = {"name": name, "capabilities": CAPS if caps is None else caps}
        if claim:
            body["claim"] = claim
        status, data = self.json("POST", "/api/screens", body, cookie=cookie, csrf=csrf)
        assert status == 200, data
        return data["screen"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)


@pytest.fixture
def rig(tmp_path):
    value = Rig(tmp_path)
    yield value
    value.close()


# -- authentication boundaries --------------------------------------------

def test_screen_page_is_public_but_everything_else_needs_a_paired_session(rig):
    status, body, headers = rig.request("GET", "/screen")
    assert status == 200 and b"SmoothCast Screen" in body
    assert headers["Content-Security-Policy"].startswith("default-src 'self'")
    # Self-hosted: no external origins anywhere in the page.
    assert b"http://" not in body and b"https://" not in body
    media = rig.add("a.mp4", b"0123456789")
    for method, path, body in [
        ("GET", "/api/screens", None),
        ("POST", "/api/screens", {"name": "x"}),
        ("GET", "/api/screens/abcdef01/poll", None),
        ("POST", "/api/screens/abcdef01/command", {"action": "stop"}),
        ("DELETE", "/api/screens/abcdef01", None),
        ("GET", f"/api/media/{media}", None),
        ("HEAD", f"/api/media/{media}", None),
    ]:
        status, _body, _h = rig.request(method, path, body)
        assert status in {401, 403}, (method, path, status)
    assert not any(c[0] == "media_path" for c in rig.calls)


def test_only_the_host_can_prepare_songs_and_never_by_path(rig, monkeypatch):
    class Owner:
        started, cancelled = [], []

        def start(self, songs):
            self.started.append(songs)
            return ""

        def cancel(self, song):
            self.cancelled.append(song)

        def view(self, song=None):
            return {"state": "ready", "song": {"state": "running", "step": "voice", "part": 0.1}}

    where = "/api/screens/preparation"
    owner = rig.server.preparer = Owner()
    song, film = rig.add("song.mp3", b"audio"), rig.add("film.mkv", b"film")
    host, host_csrf = rig.login("Host")
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(rig.server, "is_host_client", lambda client: False)
        guest, guest_csrf = rig.login("Guest")
    order = {"op": "start", "item": song}
    assert rig.request("GET", where)[0] in {401, 403}
    assert rig.request("POST", where, order, cookie=host)[0] == 403  # no CSRF token
    assert rig.json("POST", where, order, cookie=guest, csrf=guest_csrf)[0] == 403
    status, seen = rig.json("GET", f"{where}?item={song}", cookie=guest)
    assert status == 200 and seen["song"]["step"] == "voice" and seen["can_control"] is False
    assert not owner.started
    status, seen = rig.json("POST", where, order, cookie=host, csrf=host_csrf)
    assert status == 200 and seen["can_control"] is True and str(rig.tmp) not in json.dumps(seen)
    assert rig.json("POST", where, {"op": "start_queue"}, cookie=host, csrf=host_csrf)[0] == 200
    assert owner.started == [[str(rig.files[song])], [str(rig.files[song])]]
    assert rig.json("POST", where, {"op": "start", "item": "/etc/passwd"}, cookie=host, csrf=host_csrf)[0] == 404
    assert rig.json("POST", where, {"op": "start"}, cookie=host, csrf=host_csrf)[0] == 409
    assert rig.json("POST", where, {"op": "erase"}, cookie=host, csrf=host_csrf)[0] == 400
    assert rig.json("POST", where, {"op": "cancel", "item": film}, cookie=host, csrf=host_csrf)[0] == 200
    assert owner.cancelled == [str(rig.files[film])]


def test_a_room_that_starts_goes_on_with_unfinished_songs_by_itself(tmp_path, monkeypatch):
    import karaoke_prepare
    made = threading.Event()

    class Owner:
        def __init__(self, songs, *, closing, ready, changed):
            self.closing, self.sung = closing, ready
            made.set()

    monkeypatch.setattr(karaoke_prepare, "Preparer", Owner)
    monkeypatch.setattr(portal_screens_http.paths, "data_dir", lambda: tmp_path)
    quiet = Rig(tmp_path)
    assert quiet.server.preparer is None
    quiet.close()
    (tmp_path / "karaoke").mkdir()
    (tmp_path / "karaoke" / "jobs.json").write_text("{}")
    again = Rig(tmp_path)
    try:
        assert made.wait(5)
        assert not again.server.stopping.is_set()
    finally:
        again.close()


def test_lyrics_discovery_is_owner_and_generation_fenced(rig):
    cookie, csrf = rig.login("Singer")
    guest, _ = rig.login("Other")
    screen = rig.register(cookie, csrf)
    media = rig.add("song.mp3", b"audio")
    lyric = rig.files[media].with_suffix(".lrc")
    lyric.write_bytes(b"[00:01.00]One\n[00:02.00]Two")
    status, receipt = rig.json("POST", f"/api/screens/{screen['id']}/command",
                               {"action": "play", "item": media}, cookie=cookie, csrf=csrf)
    assert status == 202
    path = f"/api/screens/{screen['id']}/lyrics?item={media}&play_seq={receipt['seq']}"
    assert rig.request("GET", path)[0] in {401, 403}
    assert rig.request("GET", path, cookie=guest)[0] == 404
    status, data = rig.json("GET", path, cookie=cookie)
    assert status == 200 and data["state"] == "candidate"
    assert data["text"] == lyric.read_text(encoding="utf-8")
    assert str(rig.tmp) not in json.dumps(data)
    assert [line["text"] for line in data["document"]["lines"]] == ["One", "Two"]
    music = path.replace("/lyrics?", "/music?")
    assert data["music"] is False and rig.request("GET", music, cookie=cookie)[0] == 404
    made = rig.tmp / "made.m4a"
    made.write_bytes(b"0123456789")
    songs = rig.server.songs
    songs.profiles.keep_music(songs.recording(str(rig.files[media])), made)
    assert rig.request("GET", music, cookie=guest)[0] == 404
    status, body, headers = rig.request("GET", music, cookie=cookie, headers={"Range": "bytes=2-4"})
    assert (status, body, headers["Content-Type"]) == (206, b"234", "audio/mp4")
    lyric.write_bytes(b"x" * (portal_screen_lyrics.LYRIC_BYTES + 1))
    assert rig.json("GET", path, cookie=cookie)[1]["state"] == "unusable"
    lyric.write_bytes(b"\xff")
    assert rig.json("GET", path, cookie=cookie)[1]["state"] == "unusable"
    lyric.unlink()
    assert rig.json("GET", path, cookie=cookie)[1]["state"] == "missing"
    status, _ = rig.json("POST", f"/api/screens/{screen['id']}/command",
                         {"action": "stop"}, cookie=cookie, csrf=csrf)
    assert status == 202
    assert rig.request("GET", path, cookie=cookie)[0] == 409


def test_lyrics_discovery_does_not_follow_symlink(tmp_path):
    media = tmp_path / "song.mp3"
    media.write_bytes(b"audio")
    secret = tmp_path / "private.txt"
    secret.write_text("private", encoding="utf-8")
    try:
        media.with_suffix(".lrc").symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable")
    assert portal_screen_lyrics.local_lyrics(str(media)) == {"state": "unusable"}


def test_state_changes_need_the_csrf_token_and_a_matching_host(rig):
    cookie, csrf = rig.login()
    status, _ = rig.json("POST", "/api/screens", {"name": "x"}, cookie=cookie)
    assert status == 403
    status, _ = rig.json("POST", "/api/screens", {"name": "x"}, cookie=cookie,
                         csrf="wrong")
    assert status == 403
    status, _ = rig.json("POST", "/api/screens", {"name": "x"}, cookie=cookie,
                         csrf=csrf, host="evil.example:80")
    assert status in {400, 403}
    media = rig.add("a.mp4", b"abc")
    status, _body, _h = rig.request("GET", f"/api/media/{media}", cookie=cookie,
                                    host="rebind.example")
    assert status == 400                       # DNS-rebinding guard applies to media


def test_revoking_a_guest_drops_their_screen_and_media_access(rig):
    cookie, csrf = rig.login("Sam")
    screen = rig.register(cookie, csrf)
    media = rig.add("a.mp4", b"abc")
    assert rig.request("GET", f"/api/media/{media}", cookie=cookie)[0] == 200
    participant = rig.server.session_participant(cookie.split("=", 1)[1])
    assert rig.server.revoke_participant(participant) == 1
    assert rig.server.screens.snapshot() == []
    assert rig.request("GET", f"/api/media/{media}", cookie=cookie)[0] == 401
    assert rig.request("GET", f"/api/screens/{screen['id']}/poll", cookie=cookie)[0] == 401


def test_ending_all_guest_access_drops_every_screen(rig):
    for name in ("A", "B"):
        cookie, csrf = rig.login(name)
        rig.register(cookie, csrf, name)
    rig.server.revoke_all()
    assert rig.server.screens.snapshot() == []


# -- registration, polling and control ------------------------------------

def test_full_remote_control_round_trip_between_two_guests(rig):
    screen_cookie, screen_csrf = rig.login("TV")
    remote_cookie, remote_csrf = rig.login("Phone")
    screen = rig.register(screen_cookie, screen_csrf)
    media = rig.add("film.mp4", b"x" * 100)

    status, data = rig.json("GET", "/api/screens", cookie=remote_cookie)
    assert [s["name"] for s in data["screens"]] == ["Lounge TV"]
    status, data = rig.json("POST", f"/api/screens/{screen['id']}/command",
                            {"action": "play", "item": media, "follow": True,
                             "command_id": "c1"},
                            cookie=remote_cookie, csrf=remote_csrf)
    assert status == 202 and data["seq"] == 1

    status, polled = rig.json("GET", f"/api/screens/{screen['id']}/poll?since=0",
                              cookie=screen_cookie)
    order = polled["orders"][0]
    assert order["kind"] == "play" and order["url"] == f"/api/media/{media}"
    assert order["route"]["mode"] == "direct" and order["follow"] is True
    # Paths never reach a client, only opaque IDs and titles.
    assert str(rig.tmp) not in json.dumps(polled)

    status, _ = rig.json("POST", f"/api/screens/{screen['id']}/report",
                         {"state": "playing", "position": 3.5, "ack": 1,
                          "play_seq": 1}, cookie=screen_cookie, csrf=screen_csrf)
    assert status == 200
    status, state = rig.json("GET", "/api/status", cookie=remote_cookie)
    row = state["state"]["screens"][0]
    assert row["state"] == "playing" and row["title"] == "film.mp4"
    assert row["position"] == 3.5 and row["ready"] is True

    status, _ = rig.json("POST", f"/api/screens/{screen['id']}/command",
                         {"action": "pause"}, cookie=remote_cookie, csrf=remote_csrf)
    assert status == 202
    status, _ = rig.json("POST", f"/api/screens/{screen['id']}/command",
                         {"action": "seek", "value": "soon"},
                         cookie=remote_cookie, csrf=remote_csrf)
    assert status == 400


def test_another_guest_cannot_poll_report_or_delete_a_screen_they_do_not_own(rig):
    owner_cookie, owner_csrf = rig.login("TV")
    other_cookie, other_csrf = rig.login("Other")
    screen = rig.register(owner_cookie, owner_csrf)
    path = f"/api/screens/{screen['id']}"
    assert rig.request("GET", path + "/poll", cookie=other_cookie)[0] == 404
    assert rig.request("POST", path + "/report", {"state": "idle"},
                       cookie=other_cookie, csrf=other_csrf)[0] == 404
    assert rig.request("DELETE", path, cookie=other_cookie, csrf=other_csrf)[0] == 404
    assert rig.request("DELETE", path, cookie=owner_cookie, csrf=owner_csrf)[0] == 200
    assert rig.server.screens.snapshot() == []


def test_unsupported_methods_and_malformed_routes_are_rejected(rig):
    cookie, csrf = rig.login()
    screen = rig.register(cookie, csrf)
    for method, path in [("PUT", f"/api/screens/{screen['id']}"),
                         ("GET", f"/api/screens/{screen['id']}/command")]:
        assert rig.request(method, path, cookie=cookie, csrf=csrf)[0] in {404, 405, 401, 403}
    assert rig.request("GET", "/api/screens/ZZZZZZZZ/poll", cookie=cookie)[0] == 404
    assert rig.request("GET", "/api/media/../../etc/passwd", cookie=cookie)[0] == 404
    assert rig.request("HEAD", "/api/status", cookie=cookie)[0] == 405


def test_the_order_says_when_a_song_is_ready_for_karaoke(rig):
    cookie, csrf = rig.login("Host")
    screen = rig.register(cookie, csrf)
    items = [rig.add(name, b"x") for name in ("plain.mp3", "ready.mp3")]
    rig.server.sung = {str(rig.files[items[1]])}
    for item in items:
        status, _ = rig.json("POST", f"/api/screens/{screen['id']}/command", {"action": "play", "item": item}, cookie=cookie, csrf=csrf)
        assert status == 202
    _, polled = rig.json("GET", f"/api/screens/{screen['id']}/poll?since=0", cookie=cookie)
    assert [(order["item"], order.get("sung")) for order in polled["orders"]][-1] == (items[1], True)
    rig.server.sung = None  # no song was ever made ready here
    rig.json("POST", f"/api/screens/{screen['id']}/command", {"action": "play", "item": items[0]}, cookie=cookie, csrf=csrf)
    _, polled = rig.json("GET", f"/api/screens/{screen['id']}/poll?since=0", cookie=cookie)
    assert "sung" not in polled["orders"][-1]


def test_play_validates_the_queue_item_and_surfaces_host_refusals(rig):
    cookie, csrf = rig.login()
    screen = rig.register(cookie, csrf)
    url = f"/api/screens/{screen['id']}/command"
    assert rig.json("POST", url, {"action": "play", "item": "gone"},
                    cookie=cookie, csrf=csrf)[0] == 404
    assert rig.json("POST", url, {"action": "play"}, cookie=cookie, csrf=csrf)[0] == 400
    rig.add("a.mp4", b"abc", ident="have")
    rig.resolve_error = portal.PortalRequestError(403, "The host has turned off screens")
    status, data = rig.json("POST", url, {"action": "play", "item": "have"},
                            cookie=cookie, csrf=csrf)
    assert status == 403 and "turned off" in data["error"]


def test_unplayable_file_types_are_refused_before_any_bytes_move(rig):
    cookie, csrf = rig.login()
    screen = rig.register(cookie, csrf)
    junk = rig.add("notes.txt", b"secret")
    status, data = rig.json("POST", f"/api/screens/{screen['id']}/command",
                            {"action": "play", "item": junk}, cookie=cookie, csrf=csrf)
    assert status == 415
    assert rig.request("GET", f"/api/media/{junk}", cookie=cookie)[0] == 415


# -- following the queue ---------------------------------------------------

def test_a_following_screen_advances_and_skips_unplayable_entries(rig):
    cookie, csrf = rig.login("TV")
    screen = rig.register(cookie, csrf)
    first = rig.add("one.mp4", b"1")
    rig.add("readme.txt", b"no")            # skipped, not a stall
    third = rig.add("three.mp3", b"3")
    url = f"/api/screens/{screen['id']}"
    assert rig.json("POST", url + "/command", {"action": "play", "item": first,
                                                "follow": True},
                    cookie=cookie, csrf=csrf)[0] == 202
    rig.json("POST", url + "/report", {"state": "playing", "play_seq": 1},
             cookie=cookie, csrf=csrf)
    rig.json("POST", url + "/report", {"state": "ended", "play_seq": 1},
             cookie=cookie, csrf=csrf)
    orders = rig.json("GET", url + "/poll?since=1", cookie=cookie)[1]["orders"]
    assert [o["item"] for o in orders] == [third]
    assert orders[0]["follow"] is True and orders[0]["route"]["kind"] == "audio"
    # Queue exhausted: finishing the last item stops cleanly instead of looping.
    rig.json("POST", url + "/report", {"state": "ended", "play_seq": 2},
             cookie=cookie, csrf=csrf)
    assert rig.json("GET", url + "/poll?since=2", cookie=cookie)[1]["orders"] == []


def test_the_queue_does_not_move_on_when_a_conversion_breaks_off(rig, monkeypatch):
    program = rig.tmp / "ffmpeg"
    program.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write('film')\nraise SystemExit(1)\n")
    program.chmod(0o700)
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: str(program))
    monkeypatch.setattr(portal_media, "run_in", lambda *_args: 0.0)
    cookie, csrf = rig.login("TV")
    screen = rig.register(cookie, csrf)
    first, second = rig.add("one.mkv", b"1"), rig.add("two.mp4", b"2")
    url = f"/api/screens/{screen['id']}"
    rig.json("POST", url + "/command", {"action": "play", "item": first, "follow": True}, cookie=cookie, csrf=csrf)
    assert rig.request("GET", f"/api/media/{first}?mode=transcode&start=0", cookie=cookie)[1] == b"film"
    ended = {"state": "ended", "play_seq": 1, "position": 3.0}
    assert rig.json("POST", url + "/report", ended, cookie=cookie, csrf=csrf)[1]["again"] == 4
    assert rig.json("GET", url + "/poll?since=1", cookie=cookie)[1]["orders"] == []
    program.write_text(program.read_text().replace("SystemExit(1)", "SystemExit(0)"))
    assert rig.request("GET", f"/api/media/{first}?mode=transcode&start=3", cookie=cookie)[1] == b"film"
    assert rig.json("POST", url + "/report", ended, cookie=cookie, csrf=csrf)[1]["again"] == 0
    assert [o["item"] for o in rig.json("GET", url + "/poll?since=1", cookie=cookie)[1]["orders"]] == [second]


@pytest.mark.parametrize("interruption", ["stop", "manual_play"])
def test_late_follow_lookup_cannot_override_stop_or_manual_play(
        rig, monkeypatch, interruption):
    cookie, csrf = rig.login("TV")
    screen = rig.register(cookie, csrf)
    first = rig.add("one.mp4", b"1")
    second = rig.add("two.mp4", b"2")
    third = rig.add("three.mp4", b"3")
    url = f"/api/screens/{screen['id']}"
    command_url = url + "/command"
    rig.json("POST", command_url,
             {"action": "play", "item": first, "follow": True},
             cookie=cookie, csrf=csrf)
    rig.json("POST", url + "/report", {"state": "playing", "play_seq": 1},
             cookie=cookie, csrf=csrf)

    entered, release = threading.Event(), threading.Event()
    original_queue_rows = portal_screens_http._queue_rows

    def blocked_queue_rows(handler):
        if not entered.is_set():
            entered.set()
            assert release.wait(2.0)
        return original_queue_rows(handler)

    monkeypatch.setattr(portal_screens_http, "_queue_rows", blocked_queue_rows)
    reply = []
    report = threading.Thread(target=lambda: reply.append(rig.json(
        "POST", url + "/report", {"state": "ended", "play_seq": 1},
        cookie=cookie, csrf=csrf)), daemon=True)
    report.start()
    assert entered.wait(1.0)
    try:
        if interruption == "stop":
            status, _ = rig.json("POST", command_url, {"action": "stop"},
                                 cookie=cookie, csrf=csrf)
        else:
            status, _ = rig.json("POST", command_url,
                                 {"action": "play", "item": third},
                                 cookie=cookie, csrf=csrf)
        assert status == 202
    finally:
        release.set()
        report.join(2.0)

    assert not report.is_alive()
    orders = rig.json("GET", url + "/poll?since=0", cookie=cookie)[1]["orders"]
    assert second not in [order.get("item") for order in orders]
    if interruption == "manual_play":
        assert [order["item"] for order in orders if order["kind"] == "play"] == [first, third]
    else:
        assert orders[-1]["kind"] == "stop"


def test_uninterrupted_follow_lookup_issues_exactly_one_next_order(rig):
    cookie, csrf = rig.login("TV")
    screen = rig.register(cookie, csrf)
    first = rig.add("one.mp4", b"1")
    second = rig.add("two.mp4", b"2")
    url = f"/api/screens/{screen['id']}"
    rig.json("POST", url + "/command",
             {"action": "play", "item": first, "follow": True},
             cookie=cookie, csrf=csrf)
    rig.json("POST", url + "/report", {"state": "ended", "play_seq": 1},
             cookie=cookie, csrf=csrf)
    orders = rig.json("GET", url + "/poll?since=1", cookie=cookie)[1]["orders"]
    assert [order["item"] for order in orders] == [second]


# -- media delivery --------------------------------------------------------

def test_direct_media_supports_full_ranged_suffix_and_head_requests(rig):
    cookie, _csrf = rig.login()
    data = bytes(range(256)) * 8
    media = rig.add("clip.mp4", data)
    path = f"/api/media/{media}"
    status, body, headers = rig.request("GET", path, cookie=cookie)
    assert (status, body) == (200, data)
    assert headers["Content-Type"] == "video/mp4" and headers["Accept-Ranges"] == "bytes"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert str(rig.tmp) not in "".join(headers.values())

    status, body, headers = rig.request("GET", path, cookie=cookie,
                                        headers={"Range": "bytes=10-19"})
    assert (status, body) == (206, data[10:20])
    assert headers["Content-Range"] == f"bytes 10-19/{len(data)}"
    status, body, _ = rig.request("GET", path, cookie=cookie,
                                  headers={"Range": "bytes=2040-"})
    assert (status, body) == (206, data[2040:])
    status, body, _ = rig.request("GET", path, cookie=cookie,
                                  headers={"Range": "bytes=-5"})
    assert (status, body) == (206, data[-5:])
    status, body, _ = rig.request("GET", path, cookie=cookie,
                                  headers={"Range": "bytes=0-99999"})
    assert (status, len(body)) == (206, len(data))

    status, body, headers = rig.request("HEAD", path, cookie=cookie)
    assert status == 200 and body == b"" and headers["Content-Length"] == str(len(data))


@pytest.mark.parametrize("header", ["bytes=9999-", "bytes=5-2", "bytes=0-1,4-5",
                                    "items=0-1", "bytes=-", "bytes=--3", "bytes=x-y"])
def test_bad_ranges_get_416_and_never_leak_bytes(rig, header):
    cookie, _csrf = rig.login()
    media = rig.add("clip.mp4", b"0123456789")
    status, body, headers = rig.request("GET", f"/api/media/{media}", cookie=cookie,
                                        headers={"Range": header})
    assert status == 416 and body == b""
    assert headers["Content-Range"] == "bytes */10"


def test_symlinks_and_vanished_files_are_never_served(rig, tmp_path):
    cookie, _csrf = rig.login()
    secret = tmp_path / "secret.mp4"
    secret.write_bytes(b"private")
    link = tmp_path / "link.mp4"
    link.symlink_to(secret)
    rig.files["lnk"] = link
    rig.files["gone"] = tmp_path / "missing.mp4"
    rig.files["dir"] = tmp_path
    for item in ("lnk", "gone", "dir"):
        assert rig.request("GET", f"/api/media/{item}", cookie=cookie)[0] in {404, 415}
    assert rig.request("GET", "/api/media/unknown", cookie=cookie)[0] == 404


def test_media_slots_are_bounded_and_always_released(rig):
    cookie, _csrf = rig.login()
    media = rig.add("clip.mp4", b"abc")
    held = []
    try:
        for _ in range(portal_media.MAX_STREAMS):
            slot = portal_media.stream_slot()
            slot.__enter__()
            held.append(slot)
        assert rig.request("GET", f"/api/media/{media}", cookie=cookie)[0] == 503
    finally:
        for slot in held:
            slot.__exit__(None, None, None)
    assert rig.request("GET", f"/api/media/{media}", cookie=cookie)[0] == 200


def test_media_path_lookup_is_cached_briefly_between_range_requests(rig):
    cookie, _csrf = rig.login()
    media = rig.add("clip.mp4", b"0123456789")
    for _ in range(5):
        assert rig.request("GET", f"/api/media/{media}", cookie=cookie,
                           headers={"Range": "bytes=0-1"})[0] == 206
    assert sum(1 for call in rig.calls if call[0] == "media_path") == 1


# -- host-side conversion --------------------------------------------------

class FakeProc:
    def __init__(self, chunks):
        self.stdout = _Pipe(chunks)
        self.killed = False
        self.returncode = None

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9

    def terminate(self):
        self.kill()

    def wait(self, timeout=None):
        return self.returncode


class _Pipe:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.closed = False

    def read(self, _n):
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        self.closed = True


class _Handler:
    def __init__(self, fail_after=None):
        self.writes = []
        self.fail_after = fail_after
        outer = self

        class Wfile:
            def write(self, data):
                if outer.fail_after is not None and len(outer.writes) >= outer.fail_after:
                    raise BrokenPipeError
                outer.writes.append(data)
        self.wfile = Wfile()


def test_conversion_child_is_killed_when_the_client_disconnects(tmp_path, monkeypatch):
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    source = tmp_path / "a.mkv"
    source.write_bytes(b"x")
    procs = []

    def popen(command, **kwargs):
        assert kwargs["bufsize"] == 0  # first playable bytes must not wait for CHUNK
        procs.append(FakeProc([b"a" * 10, b"b" * 10, b"c" * 10]))
        assert command[0] == "/usr/bin/ffmpeg" and f"file:{source}" in command
        return procs[0]

    handler = _Handler(fail_after=1)
    sent = []
    portal_media.serve_transcode(handler, source, "video", 0, "video/mp4",
                                 write_headers=lambda s, h: sent.append((s, h)),
                                 popen=popen)
    assert sent[0][0] == 200 and "Content-Length" not in sent[0][1]
    assert procs[0].killed and procs[0].stdout.closed
    # The next conversion can start: the slot was released.
    with portal_media.transcode_slot():
        pass


def test_conversion_reports_failure_instead_of_empty_200(tmp_path, monkeypatch):
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    source = tmp_path / "a.mkv"
    source.write_bytes(b"x")
    with pytest.raises(portal_media.MediaError) as info:
        portal_media.serve_transcode(
            _Handler(), source, "video", 0, "video/mp4",
            write_headers=lambda *_a: pytest.fail("headers sent before data"),
            popen=lambda *_a, **_k: FakeProc([]))
    assert info.value.status == 502


def test_conversion_is_refused_without_ffmpeg_and_at_the_concurrency_cap(
        tmp_path, monkeypatch):
    source = tmp_path / "a.mkv"
    source.write_bytes(b"x")
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: None)
    with pytest.raises(portal_media.MediaError) as info:
        portal_media.serve_transcode(_Handler(), source, "video", 0, "video/mp4",
                                     write_headers=lambda *_a: None)
    assert info.value.status == 503
    monkeypatch.setattr(portal_media, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    held = [portal_media.transcode_slot() for _ in range(portal_media.MAX_TRANSCODES)]
    for slot in held:
        slot.__enter__()
    try:
        with pytest.raises(portal_media.MediaError) as info:
            portal_media.serve_transcode(_Handler(), source, "video", 0, "video/mp4",
                                         write_headers=lambda *_a: None)
        assert info.value.status == 503
    finally:
        for slot in held:
            slot.__exit__(None, None, None)


def test_ffmpeg_command_is_bounded_and_streams_fragmented_mp4():
    video = portal_media.ffmpeg_command("ffmpeg", "/m/film.mkv", "video", 90.5)
    assert video[video.index("-ss") + 1] == "90.500"
    assert video.index("-ss") < video.index("-i")        # fast input seek
    assert "-sn" in video and video[-3:] == ["-f", "mp4", "pipe:1"]
    assert "frag_keyframe+empty_moov+default_base_moof" in video
    audio = portal_media.ffmpeg_command("ffmpeg", "/m/a.flac", "audio", 0)
    assert "-vn" in audio and "-ss" not in audio and "libx264" not in audio
    clamped = portal_media.ffmpeg_command("ffmpeg", "/m/a.mkv", "video", 10**9)
    assert float(clamped[clamped.index("-ss") + 1]) == portal_media.MAX_START_SECONDS


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg")
def test_real_conversion_streams_playable_mp4_to_a_screen(rig, tmp_path):
    source = tmp_path / "tiny.avi"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "mpeg4",
         "-c:a", "mp3", str(source)], check=True, timeout=60)
    rig.files["tiny"] = source
    rig.queue.append({"id": "tiny", "title": "tiny.avi", "duration": 1.0})
    cookie, csrf = rig.login()
    screen = rig.register(cookie, csrf)
    status, data = rig.json("POST", f"/api/screens/{screen['id']}/command",
                            {"action": "play", "item": "tiny"}, cookie=cookie, csrf=csrf)
    assert status == 202
    order = rig.json("GET", f"/api/screens/{screen['id']}/poll?since=0",
                     cookie=cookie)[1]["orders"][0]
    assert order["route"]["mode"] == "transcode" and order["route"]["reason"]
    status, body, headers = rig.request("GET", order["url"], cookie=cookie)
    assert status == 200 and headers["Content-Type"] == "video/mp4"
    assert body[4:8] == b"ftyp" and b"moof" in body and len(body) > 1000
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", "-"],
        input=body, capture_output=True, timeout=30)
    assert b"h264" in probe.stdout and b"aac" in probe.stdout


def test_screens_never_touch_the_hosts_own_playback_session(rig):
    """Only read-only status and path lookups may reach the GTK owner."""
    screen_cookie, screen_csrf = rig.login("TV")
    remote_cookie, remote_csrf = rig.login("Phone")
    screen = rig.register(screen_cookie, screen_csrf)
    media = rig.add("film.mp4", b"x" * 10)
    url = f"/api/screens/{screen['id']}/command"
    for body in ({"action": "play", "item": media, "follow": True},
                 {"action": "pause"}, {"action": "resume"},
                 {"action": "seek", "value": 3}, {"action": "volume", "value": 20},
                 {"action": "stop"}):
        assert rig.json("POST", url, body, cookie=remote_cookie,
                        csrf=remote_csrf)[0] == 202
    rig.request("GET", f"/api/media/{media}", cookie=screen_cookie)
    assert {call[0] for call in rig.calls} <= {"status", "media_path"}


def test_status_http_reads_snapshot_while_gtk_dispatcher_is_blocked(tmp_path):
    now = [100.0]
    snapshot = portal_status.PublishedStatus(clock=lambda: now[0])
    snapshot.publish({"title": "Cached", "state": "PLAYING", "queue": []})
    rig = Rig(tmp_path, status_snapshot=snapshot.read)
    entered, release = threading.Event(), threading.Event()
    dispatch_calls = []

    def blocked_dispatch(operation, _payload):
        dispatch_calls.append(operation)
        entered.set()
        release.wait()
        return {"title": "Live", "state": "PLAYING", "queue": []}

    rig.server.dispatch = blocked_dispatch
    blocker = threading.Thread(target=lambda: rig.server.dispatch("status", {}), daemon=True)
    blocker.start()
    assert entered.wait(5.0)
    try:
        guests = [rig.login(f"Guest {index}")[0] for index in range(32)]

        def read_status(cookie):
            return rig.json("GET", "/api/status", cookie=cookie)

        # ``release`` is never set while these run: if any read were served
        # through the blocked GTK dispatcher it would not return at all (the
        # timeout only bounds the failure case; success is not time-based).
        with ThreadPoolExecutor(max_workers=32) as pool:
            futures = [pool.submit(read_status, cookie) for cookie in guests]
            replies = [future.result(timeout=30) for future in futures]
        assert not release.is_set()
        assert all(status == 200 for status, _data in replies)
        assert all(data["state"]["title"] == "Cached" for _status, data in replies)
        assert all("snapshot_age_ms" in data["state"] for _status, data in replies)
        assert dispatch_calls == ["status"]
        first_age = replies[0][1]["state"]["snapshot_age_ms"]
        now[0] += 0.5
        status, later = rig.json("GET", "/api/status", cookie=guests[0])
        assert status == 200
        assert later["state"]["snapshot_age_ms"] >= first_age + 500
        assert later["state"]["snapshot_version"] == 1
    finally:
        release.set()
        blocker.join(3.0)
        rig.close()


def test_join_qr_is_public_png_for_bound_ip_and_never_contains_pin(rig, monkeypatch):
    """Idle screen QR is a room URL, not an authenticated/private token."""
    import struct

    actual = portal_join.qr_png
    seen = []

    def capture(url):
        seen.append(url)
        return actual(url)

    monkeypatch.setattr(portal_join, "qr_png", capture)
    status, data, headers = rig.request("GET", "/join-qr.png")
    assert status == 200
    assert headers["Content-Type"] == "image/png"
    assert headers["Cache-Control"] == "no-store"
    assert data[:8] == bytes.fromhex("89504e470d0a1a0a")
    width, height = struct.unpack(">II", data[16:24])
    assert width == height and width >= 100
    assert seen == [f"http://127.0.0.1:{rig.port}/"]
    assert PIN not in seen[0] and "?" not in seen[0]
    assert rig.request("GET", "/join-qr.png", host="evil.example")[0] == 400


@pytest.mark.parametrize("stable", ["http://smoothcast.local/", "http://smoothcast.local:8080/"])
def test_join_qr_prefers_the_stable_server_join_url_while_slate_stays_numeric(rig, monkeypatch, stable):
    seen_qr, seen_slate = [], []
    actual_qr, actual_slate = portal_join.qr_png, portal_join.render_join_slate

    def capture_qr(url):
        seen_qr.append(url)
        return actual_qr(url)

    def capture_slate(url, name):
        seen_slate.append(url)
        return actual_slate(url, name)

    monkeypatch.setattr(portal_join, "qr_png", capture_qr)
    monkeypatch.setattr(portal_join, "render_join_slate", capture_slate)
    rig.server.join_url = lambda: stable
    assert rig.request("GET", "/join-qr.png")[0] == 200
    assert rig.request("GET", "/join-slate.png")[0] == 200
    # The QR route encodes the stable name; slate rendering calls qr_png again
    # with the numeric endpoint the TV reached.
    assert seen_qr[0] == stable
    assert f"http://127.0.0.1:{rig.port}/" in seen_qr
    # The idle-TV slate keeps the numeric endpoint (#419 fallback).
    assert seen_slate == [f"http://127.0.0.1:{rig.port}/"]


def test_join_qr_falls_back_to_the_bound_ip_without_an_entry_name(rig, monkeypatch):
    seen = []
    actual = portal_join.qr_png

    def capture(url):
        seen.append(url)
        return actual(url)

    monkeypatch.setattr(portal_join, "qr_png", capture)
    rig.server.join_url = lambda: None
    assert rig.request("GET", "/join-qr.png")[0] == 200
    assert seen == [f"http://127.0.0.1:{rig.port}/"]


def test_live_invitation_and_qr_are_fenced_to_the_same_address(rig, monkeypatch):
    from urllib.parse import urlencode

    stable = "http://smoothcast.local/"
    rig.server.join_url = lambda: stable
    status, body, headers = rig.request("GET", "/join-info.json")
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert json.loads(body)["url"] == stable and PIN not in body.decode()
    assert rig.request("GET", "/join-info.json", host="evil.example")[0] == 400
    old_qr = "/join-qr.png?" + urlencode({"url": stable})
    monkeypatch.setattr(portal_join, "qr_png", lambda url: url.encode())
    assert rig.request("GET", old_qr)[:2] == (200, stable.encode())
    stable = "http://smoothcast-2.local:8081/"
    assert rig.request("GET", old_qr)[0] == 409
    assert json.loads(rig.request("GET", "/join-info.json")[1])["url"] == stable
    assert rig.request("GET", "/join-qr.png?" + urlencode({"url": stable}))[:2] == (200, stable.encode())
    assert rig.request("GET", "/join-qr.png?url=http://evil.example/")[0] == 409


def test_invitation_direct_fallback_and_loopback_only():
    from types import SimpleNamespace
    from portal_screens_http import _invite_addresses

    server = SimpleNamespace(server_address=("192.168.1.5", 8080), join_url=lambda: "http://smoothcast.local/")
    assert _invite_addresses(server) == {"url": "http://smoothcast.local/", "direct_url": "http://192.168.1.5:8080/"}
    server.join_url = lambda: "http://evil.example/"
    assert _invite_addresses(server) == {"url": "http://192.168.1.5:8080/", "direct_url": "http://192.168.1.5:8080/"}
    server.server_address = ("127.0.0.1", 8080)
    assert _invite_addresses(server) == {"url": None, "direct_url": None}


def test_join_qr_invalid_binding_fails_closed_without_secret(rig, monkeypatch):
    def invalid(_url):
        raise ValueError("invalid internal address")

    monkeypatch.setattr(portal_join, "qr_png", invalid)
    status, data, _headers = rig.request("GET", "/join-qr.png")
    assert status == 503
    assert PIN.encode() not in data
    assert b"invalid internal address" not in data


def test_join_slate_is_public_full_hd_png_without_pin(rig, monkeypatch):
    import struct

    seen = []
    actual = portal_join.render_join_slate

    def capture(url, name):
        seen.append(url)
        return actual(url, name)

    monkeypatch.setattr(portal_join, "render_join_slate", capture)
    status, data, headers = rig.request("GET", "/join-slate.png")
    assert status == 200
    assert headers["Content-Type"] == "image/png"
    assert struct.unpack(">II", data[16:24]) == (1920, 1080)
    assert seen == [f"http://127.0.0.1:{rig.port}/"]
    assert PIN not in seen[0]
    assert rig.request("GET", "/join-slate.png", host="evil.example")[0] == 400


def test_join_slate_invalid_binding_fails_closed(rig, monkeypatch):
    def invalid(_url, _name):
        raise ValueError("invalid internal address")

    monkeypatch.setattr(portal_join, "render_join_slate", invalid)
    status, data, _headers = rig.request("GET", "/join-slate.png")
    assert status == 503
    assert b"invalid internal address" not in data


def _polled(rig):
    cookie, csrf = rig.login("TV")
    screen = rig.register(cookie, csrf)
    return rig.json("GET", f"/api/screens/{screen['id']}/poll?since=0", cookie=cookie)[1]


def test_screen_poll_reports_whether_the_shared_queue_is_empty(tmp_path):
    queue = []
    snapshot = {"title": "x", "state": "IDLE", "queue": queue}
    rig = Rig(tmp_path, status_snapshot=lambda: snapshot)
    try:
        assert _polled(rig)["queue_empty"] is True
        queue.append({"id": "abcd1234", "title": "Film"})
        assert _polled(rig)["queue_empty"] is False
        # The hint comes from the cached snapshot, never a GTK dispatch.
        assert not any(call[0] == "status" for call in rig.calls)
    finally:
        rig.close()


@pytest.mark.parametrize("snapshot", [None, "broken", {"queue": "x"}, {}])
def test_screen_poll_omits_queue_hint_when_unknown_or_snapshot_fails(tmp_path, snapshot):
    def read():
        if snapshot == "broken":
            raise RuntimeError("not ready")
        return snapshot

    rig = Rig(tmp_path, status_snapshot=read)
    try:
        polled = _polled(rig)
        assert polled["ok"] is True and "queue_empty" not in polled
    finally:
        rig.close()


def test_get_single_screen_serves_its_public_row_and_404s_unknown(rig):
    assert rig.request("GET", "/api/screens/abcdef01")[0] in {401, 403}
    cookie, csrf = rig.login("Sam")
    screen = rig.register(cookie, csrf)
    status, body, _h = rig.request("GET", f"/api/screens/{screen['id']}", cookie=cookie)
    assert status == 200
    row = json.loads(body)["screen"]
    assert row["id"] == screen["id"] and "owner" not in row and "key" not in row
    assert rig.request("GET", "/api/screens/abcdef01", cookie=cookie)[0] == 404


def test_local_preview_fences_ranges_and_rechecks_access(rig):
    item = rig.add("preview.mp4", b"0123456789")
    url = f"/api/media/{item}?preview=1"
    assert rig.request("GET", url)[0] == 401
    cookie, _ = rig.login()
    status, doc = rig.json("GET", url, cookie=cookie)
    assert status == 200 and doc["mime"] == "video/mp4"
    assert set(doc) == {"ok", "mime", "generation"}
    stream = url + "&generation=" + doc["generation"]
    status, body, headers = rig.request("GET", stream, cookie=cookie, headers={"Range": "bytes=2-4"})
    assert (status, body, headers["Content-Range"]) == (206, b"234", "bytes 2-4/10")
    assert rig.request("HEAD", stream, cookie=cookie)[0] == 200
    assert rig.request("GET", url + "&mode=transcode", cookie=cookie)[0] == 400
    rig.files[item].write_bytes(b"replacement")
    assert rig.request("GET", stream, cookie=cookie)[0] == 409
    rig.server.media_paths.put(item, {"path": str(rig.files[item])})
    rig.resolve_error = portal.PortalRequestError(403, "Screens disabled")
    assert rig.request("GET", url, cookie=cookie)[0] == 403
    assert rig.request("GET", stream, cookie=cookie)[0] == 403
    assert not any(action in {"seek", "play_pause", "stop", "queue_play"} for action, _ in rig.calls)


def test_local_preview_refuses_unsupported_and_empty_media(rig):
    cookie, _ = rig.login()
    for name, data, expected in (("growing.partial", b"abc", 415), ("empty.mp4", b"", 409)):
        item = rig.add(name, data)
        assert rig.request("GET", f"/api/media/{item}?preview=1", cookie=cookie)[0] == expected


def test_prepared_local_rendition_http_end_to_end(rig, tmp_path):
    """Real verification/cache and HTTP range delivery; only encoder is a fake."""
    import tempfile
    from portal_local_preview_http import Renditions
    from portal_local_rendition_admission import RenditionAdmission
    from portal_local_rendition_cache import RenditionCache

    encoded = []
    payload = b"prepared-compatible-fixture"

    def prepare(path, directory, kind, generation, **kwargs):
        encoded.append((path, kind, generation))
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(payload)
        return target

    rig.server.local_renditions.close()
    rig.server.local_renditions = Renditions(lambda: RenditionAdmission(
        tmp_path / "renditions", cache_factory=lambda root: RenditionCache(
            root, budget=2*1024**2, job_bytes=2*1024**2, prepare=prepare)))
    item = rig.add("original.avi", b"original media")
    url = f"/api/media/{item}?preview=1"
    prepare_url = url + "&prepare=1"
    cookie, csrf = rig.login()
    assert rig.request("GET", prepare_url)[0] == 401
    assert rig.request("GET", prepare_url, cookie=cookie)[0] == 403
    assert rig.request("GET", prepare_url, cookie=cookie, csrf="wrong")[0] == 403
    assert rig.request("HEAD", prepare_url, cookie=cookie, csrf=csrf)[0] == 400
    assert rig.server.local_renditions.get() is None
    assert rig.request("GET", url, cookie=cookie)[0] == 415

    status, doc = rig.json("GET", prepare_url, cookie=cookie, csrf=csrf)
    assert status == 202 and doc["state"] == "verifying"
    generation = doc["generation"]
    poll = prepare_url + "&generation=" + generation
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, doc = rig.json("GET", poll, cookie=cookie, csrf=csrf)
        if status == 200:
            break
        assert status == 202
        time.sleep(.01)
    assert status == 200 and doc["mime"] == "video/mp4"
    assert set(doc) == {"ok", "generation", "rendition", "mime", "delivery"}
    # The default profile really re-encodes, and the route says only that (#5153).
    assert doc["delivery"]["chip"] == "Transcode" and doc["delivery"]["reason"]
    assert doc["generation"] == generation
    stream = url + "&generation=" + generation + "&rendition=" + doc["rendition"]
    assert rig.request("GET", stream)[0] == 401
    status, body, headers = rig.request("GET", stream, cookie=cookie, headers={"Range": "bytes=2-6"})
    assert (status, body) == (206, payload[2:7])
    assert headers["Content-Range"] == f"bytes 2-6/{len(payload)}"
    assert headers["Content-Type"] == "video/mp4"
    assert headers["Cache-Control"] == "private, no-store"
    assert rig.request("HEAD", stream, cookie=cookie)[0] == 200
    assert rig.request("GET", stream.replace(doc["rendition"], "0"*64), cookie=cookie)[0] == 409
    other, other_csrf = rig.login("Second browser")
    assert rig.request("GET", poll, cookie=other, csrf=csrf)[0] == 403
    assert rig.json("GET", poll, cookie=other, csrf=other_csrf) == (200, doc)
    assert len(encoded) == 1
    rig.resolve_error = portal.PortalRequestError(403, "Screens disabled")
    assert rig.request("GET", stream, cookie=cookie)[0] == 403
    rig.resolve_error = None
    rig.files[item].write_bytes(b"replaced")
    assert rig.request("GET", stream, cookie=cookie)[0] == 409
    assert rig.request("GET", poll, cookie=cookie, csrf=csrf)[0] == 409
    del rig.files[item]
    assert rig.request("GET", stream, cookie=cookie)[0] == 404
    assert {action for action, _ in rig.calls} <= {"status", "media_path"}


def test_prepared_local_rendition_reports_storage_exhaustion(rig, tmp_path):
    """A full host disk is reported as capacity, never as unreadable media (#5144)."""
    import guest_messages
    from portal_local_preview_http import Renditions
    from portal_local_rendition_admission import RenditionAdmission
    from portal_local_rendition_cache import RenditionCache

    def prepare(*_args, **_kwargs):
        raise portal_media.MediaError(507, guest_messages.NO_SPACE)

    rig.server.local_renditions.close()
    rig.server.local_renditions = Renditions(lambda: RenditionAdmission(
        tmp_path / "renditions", cache_factory=lambda root: RenditionCache(
            root, budget=2*1024**2, job_bytes=2*1024**2, prepare=prepare,
            disk_usage=lambda _: SimpleNamespace(free=0))))
    item = rig.add("original.avi", b"original media")
    prepare_url = f"/api/media/{item}?preview=1&prepare=1"
    cookie, csrf = rig.login()
    status, doc = rig.json("GET", prepare_url, cookie=cookie, csrf=csrf)
    assert status == 202 and doc["state"] == "verifying"
    poll = prepare_url + "&generation=" + doc["generation"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, doc = rig.json("GET", poll, cookie=cookie, csrf=csrf)
        if status != 202:
            break
        time.sleep(.01)
    assert (status, doc) == (507, {"ok": False, "error": guest_messages.NO_SPACE})
    # Still no room: the state stays actionable and no further encoder runs.
    assert rig.json("GET", poll, cookie=cookie, csrf=csrf) == (507, doc)
    assert {action for action, _ in rig.calls} <= {"status", "media_path"}


def test_local_soundtrack_selection_end_to_end(rig, tmp_path):
    """Track evidence, selection, per-track rendition and ranged read (#5030)."""
    import tempfile
    from portal_local_preview_http import Renditions
    from portal_local_rendition_admission import RenditionAdmission
    from portal_local_rendition_cache import RenditionCache

    facts = {"streams": [
        {"index": 0, "codec_type": "video", "codec_name": "h264", "profile": "High",
         "level": 41, "pix_fmt": "yuv420p", "width": 1920, "height": 1080,
         "disposition": {"default": 1}},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "profile": "LC",
         "channels": 2, "tags": {"language": "eng"}, "disposition": {"default": 1}},
        {"index": 2, "codec_type": "audio", "codec_name": "aac", "profile": "LC",
         "channels": 2, "tags": {"language": "deu"}, "disposition": {}},
    ]}
    encoded = []

    def prepare(path, directory, kind, generation, **kwargs):
        route = kwargs.get("route")
        encoded.append((kind, route.audio_index if route else None))
        target = Path(tempfile.mkdtemp(dir=directory)) / "media.mp4"
        target.write_bytes(b"track-%d" % (route.audio_index if route else 0))
        return target

    rig.server.local_renditions.close()
    rig.server.local_renditions = Renditions(lambda: RenditionAdmission(
        tmp_path / "renditions", probe=lambda *_a, **_kw: facts,
        cache_factory=lambda root: RenditionCache(
            root, budget=2 * 1024**2, job_bytes=2 * 1024**2, prepare=prepare)))
    item = rig.add("original.mkv", b"original media")
    url = f"/api/media/{item}?preview=1"
    cookie, csrf = rig.login()
    status, doc = rig.json("GET", url, cookie=cookie)
    assert status == 200
    generation = doc["generation"]

    tracks = url + "&tracks=1&generation=" + generation
    assert rig.request("GET", tracks, cookie=cookie, csrf=csrf)[0] == 202
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, doc = rig.json("GET", tracks, cookie=cookie, csrf=csrf)
        if status == 200:
            break
        assert status == 202
        time.sleep(.01)
    assert status == 200
    assert [row["index"] for row in doc["audio_tracks"]] == [1, 2]
    assert all(row["available"] for row in doc["audio_tracks"])
    assert doc["audio_tracks"][1]["label"] == "deu · AAC 2ch"
    assert rig.request("GET", tracks, cookie=cookie)[0] == 403      # confirmation required

    select = url + "&prepare=1&generation=" + generation + "&audio=2"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, doc = rig.json("GET", select, cookie=cookie, csrf=csrf)
        if status == 200:
            break
        assert status == 202
        time.sleep(.01)
    assert status == 200 and doc["audio"] == 2 and doc["mime"] == "video/mp4"
    assert encoded == [("video", 2)]
    stream = url + "&generation=" + generation + "&rendition=" + doc["rendition"] + "&audio=2"
    status, body, headers = rig.request("GET", stream, cookie=cookie,
                                        headers={"Range": "bytes=0-6"})
    assert (status, body) == (206, b"track-2")
    assert headers["Content-Range"] == f"bytes 0-6/{len(b'track-2')}"
    # The same rendition without its soundtrack is never silently mis-served.
    assert rig.request("GET", url + "&generation=" + generation
                       + "&rendition=" + doc["rendition"], cookie=cookie)[0] == 409
    # A different soundtrack is its own bounded preparation.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, other = rig.json("GET", url + "&prepare=1&generation=" + generation + "&audio=1",
                                 cookie=cookie, csrf=csrf)
        if status == 200:
            break
        assert status == 202 and other["audio"] == 1
        time.sleep(.01)
    assert status == 200 and other["rendition"] != doc["rendition"]
    assert encoded == [("video", 2), ("video", 1)]
    assert {action for action, _ in rig.calls} <= {"status", "media_path"}


@pytest.mark.parametrize("query", [
    "preview=1&preview=", "preview=1&prepare=", "preview=1&prepare=1&prepare=1",
    "preview=1&rendition=" + "a"*64, "preview=1&retry=1",
    "preview=1&prepare=1&digest=" + "a"*64,
    "preview=1&prepare=1&path=/private/file",
    "prepare=1", "rendition=" + "a"*64,
    "preview=1&" + "&".join(f"x{i}=1" for i in range(9)),
    "preview=1&prepare=1&audio=abc",
    "preview=1&prepare=1&audio=70000",
    "preview=1&rendition=" + "a"*64 + "&audio=2&retry=1",
])
def test_local_preparation_rejects_malformed_queries_without_admission(rig, query):
    item = rig.add("original.mp4", b"original")
    cookie, csrf = rig.login()
    assert rig.request("GET", f"/api/media/{item}?{query}", cookie=cookie, csrf=csrf)[0] == 400
    assert rig.server.local_renditions.get() is None


def test_native_local_play_never_creates_rendition_service(rig):
    item = rig.add("native.mp4", b"native")
    cookie, _ = rig.login()
    url = f"/api/media/{item}?preview=1"
    status, descriptor = rig.json("GET", url, cookie=cookie)
    assert status == 200
    stream = url + "&generation=" + descriptor["generation"]
    assert rig.request("GET", stream, cookie=cookie)[:2] == (200, b"native")
    assert rig.server.local_renditions.get() is None


def test_local_preview_is_revoked_with_the_guest_session_on_every_route(rig):
    item = rig.add("revoke.mp4", b"0123456789")
    cookie, _ = rig.login("Sam")
    url = f"/api/media/{item}?preview=1"
    status, doc = rig.json("GET", url, cookie=cookie)
    assert status == 200
    stream = url + "&generation=" + doc["generation"]
    routes = [url, stream, stream + "&tracks=1", url + "&prepare=1&generation=" + doc["generation"]]
    assert rig.request("GET", stream, cookie=cookie)[0] == 200
    participant = rig.server.session_participant(cookie.split("=", 1)[1])
    assert rig.server.revoke_participant(participant) == 1
    for route in routes:
        assert rig.request("GET", route, cookie=cookie)[0] == 401, route
        assert rig.request("HEAD", route, cookie=cookie)[0] == 401, route
    assert rig.request("GET", url)[0] == 401


def test_local_preview_stops_when_the_queue_item_is_removed(rig):
    item = rig.add("gone.mp4", b"0123456789")
    cookie, _ = rig.login()
    url = f"/api/media/{item}?preview=1"
    status, doc = rig.json("GET", url, cookie=cookie)
    stream = url + "&generation=" + doc["generation"]
    assert rig.request("GET", stream, cookie=cookie)[0] == 200
    del rig.files[item]
    rig.queue.clear()
    assert rig.request("GET", url, cookie=cookie)[0] == 404
    assert rig.request("GET", stream, cookie=cookie)[0] == 404
    assert not any(action in {"seek", "play_pause", "stop", "queue_play"} for action, _ in rig.calls)


def test_local_preview_session_does_not_authorise_another_guest(rig):
    item = rig.add("acl.mp4", b"0123456789")
    first, _ = rig.login("Ann")
    second, _ = rig.login("Bob")
    url = f"/api/media/{item}?preview=1"
    status, doc = rig.json("GET", url, cookie=first)
    stream = url + "&generation=" + doc["generation"]
    participant = rig.server.session_participant(first.split("=", 1)[1])
    rig.server.revoke_participant(participant)
    assert rig.request("GET", stream, cookie=first)[0] == 401
    assert rig.request("GET", stream, cookie=second)[0] == 200


def test_progressive_prepared_routes_serve_verified_fragments(rig, tmp_path):
    """Playlist, init and fragments: ledger-only names, verified bytes, fresh authority (#5032)."""
    import hashlib
    import portal_local_progressive as ledger
    from portal_local_segments import SegmentStore

    item = rig.add("original.avi", b"original media")
    cookie, _ = rig.login()
    other, _ = rig.login("Second browser")
    url = f"/api/media/{item}?preview=1"
    # The route identifies the file by fstat of an open handle; path.stat() differs on Windows.
    from portal_local_preview_http import _generation
    generation = _generation(rig.files[item])
    base = f"{url}&generation={generation}&progressive="
    assert rig.request("GET", base + "playlist.m3u8")[0] == 401
    # Nothing published yet: honest 409, never a guessed playlist.
    assert rig.request("GET", base + "playlist.m3u8", cookie=cookie)[0] == 409

    pub = ledger.Publication(generation, startup_ms=2000)
    store = SegmentStore(tmp_path / "segments", generation)
    rig.server.local_progressive.register(pub, store)
    init, seg0, seg1 = b"INITBYTES", b"segment-zero-bytes", b"segment-one"
    assert pub.publish_init(generation, *store.put("init", init))
    assert pub.publish(generation, ledger.Fragment(0, 0, 1500, *store.put(0, seg0)))
    # Not seekable/ready yet (under startup threshold): still preparing.
    assert rig.request("GET", base + "playlist.m3u8", cookie=cookie)[0] == 409
    assert pub.publish(generation, ledger.Fragment(1, 1500, 3000, *store.put(1, seg1)))

    status, body, headers = rig.request("GET", base + "playlist.m3u8", cookie=cookie)
    assert status == 200 and headers["Cache-Control"] == "private, no-store"
    assert headers["Content-Type"] == "application/vnd.apple.mpegurl"
    assert b"progressive=0.m4s" in body and b"progressive=1.m4s" in body
    assert b"progressive=2.m4s" not in body and b"token/" not in body
    # Every playlist URI is a query-only reference that the same route serves.
    import re as _re
    uris = _re.findall(rb'^(\?[^"\n]+)$|URI="(\?[^"]+)"', body, _re.M)
    uris = [a or b for a, b in uris]
    assert len(uris) == 3
    for uri in uris:
        suffix = uri.decode().split("progressive=")[1]
        assert uri.decode().startswith(f"?preview=1&generation={generation}&progressive=")
        assert rig.request("GET", base.split("?")[0] + uri.decode(), cookie=cookie)[0] == 200, suffix
    assert rig.request("GET", base + "init.mp4", cookie=cookie)[1] == init
    status, body, headers = rig.request("GET", base + "0.m4s", cookie=cookie,
                                        headers={"Range": "bytes=3-6"})
    assert (status, body, headers["Content-Range"]) == (206, seg0[3:7], f"bytes 3-6/{len(seg0)}")
    assert headers["Cache-Control"] == "private, no-store"
    assert rig.request("GET", base + "0.m4s", cookie=cookie,
                       headers={"Range": "bytes=0-1,3-4"})[0] == 416
    assert rig.request("GET", base + "0.m4s", cookie=cookie,
                       headers={"Range": "bytes=999-"})[0] == 416
    assert rig.request("HEAD", base + "1.m4s", cookie=cookie)[0] == 200
    assert rig.request("GET", base + "2.m4s", cookie=cookie)[0] == 404
    # Names are matched, never joined: traversal and malformed names are 400.
    for bad in ("../x", "01.m4s", "1.m4s/x", "init.mp4%00", "playlist", "100000.m4s", ""):
        assert rig.request("GET", base + bad, cookie=cookie)[0] == 400, bad
    for extra in ("&prepare=1", "&rendition=" + "a" * 64, "&audio=1", "&tracks=1"):
        assert rig.request("GET", base + "init.mp4" + extra, cookie=cookie)[0] == 400
    assert rig.request("GET", f"{url}&progressive=init.mp4", cookie=cookie)[0] == 400
    # Corrupt on-disk fragment fails the digest check; no bytes leak.
    target = tmp_path / "segments" / generation / "1.m4s"
    target.write_bytes(b"x" * len(seg1))
    assert rig.request("GET", base + "1.m4s", cookie=cookie)[0] == 409
    assert hashlib.sha256(seg0).hexdigest() == pub.snapshot(generation)["segments"][0].digest
    # Authority is re-checked per request.
    participant = rig.server.session_participant(other.split("=", 1)[1])
    rig.server.revoke_participant(participant)
    assert rig.request("GET", base + "init.mp4", cookie=other)[0] == 401
    rig.resolve_error = portal.PortalRequestError(403, "Screens disabled")
    assert rig.request("GET", base + "init.mp4", cookie=cookie)[0] == 403
    rig.resolve_error = None
    rig.files[item].write_bytes(b"replaced source")
    assert rig.request("GET", base + "init.mp4", cookie=cookie)[0] == 409
    del rig.files[item]
    rig.queue.clear()
    assert rig.request("GET", base + "init.mp4", cookie=cookie)[0] == 404
    pub.cancel()
    store.close()
    assert not any(a in {"seek", "play_pause", "stop", "queue_play"} for a, _ in rig.calls)
