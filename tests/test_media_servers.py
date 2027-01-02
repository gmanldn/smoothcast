"""Films from a Jellyfin, Emby or Plex server the home already runs, through a real room (#493)."""
import json
import logging
import os
import socket
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import media_servers
import media_servers_http as web
import task_runtime
from media_servers_fake import JPEG, PASSWORD, FakePlex, FakeServer, until
from test_portal import PortalRig, login

TOKEN = "recorded-token-1"


class Room:
    """A room with a host and a guest signed in; ``ask`` returns ``(status, answer)``."""

    def __init__(self, path):
        self.rig = PortalRig()
        self.path, self.now = path / "media-servers.json", 1000.0
        self.runtime = task_runtime.Runtime()
        self.service = self.rig.server.media_servers = self.fresh()
        self.rig.server.is_host_client = lambda _client: True
        self.host = self._enter("Host")
        self.rig.server.is_host_client = lambda _client: False
        self.guest = self._enter("Guest")
        self.replies = []

    def fresh(self):
        return media_servers.MediaServers(self.path, runtime=self.runtime, clock=lambda: self.now)

    def _enter(self, name):
        _status, body, cookie = login(self.rig, name=name)
        return cookie, body["csrf"]

    def ask(self, path, body, who=None):
        cookie, csrf = who or self.guest
        status, raw, _headers = self.rig.request("POST", path, body, cookie=cookie, csrf=csrf,
                                                 origin=f"http://{self.rig.host}")
        self.replies.append(raw)
        return status, json.loads(raw)

    def connect(self, fake, password=PASSWORD, address=None):
        return self.ask("/api/settings/servers", {"op": "add", "address": address or fake.address, "name": "host",
                                                  "password": password}, self.host)

    def films(self, **body):
        return self.ask("/api/servers/films", body)[1]["servers"]

    def play(self, server, fake, **body):
        return self.ask("/api/servers/play", {"server": server, "player": fake.app, **body})

    def poster(self, server, film):
        return self.rig.request("GET", f"/api/libraries/servers/poster?server={server}&film={film}",
                                cookie=self.guest[0])

    def close(self):
        self.rig.close()
        self.runtime.shutdown()


@pytest.fixture
def room(tmp_path):
    made = Room(tmp_path)
    yield made
    made.close()


@pytest.fixture(params=["jellyfin", "emby"])
def fake(request):
    made = FakeServer(request.param)
    yield made
    made.close()


@pytest.fixture
def jellyfin():
    made = FakeServer()
    yield made
    made.close()


@pytest.fixture
def server(room, fake):
    status, answer = room.connect(fake)
    assert status == 200
    return answer["servers"][0]["id"]


def test_the_host_signs_in_and_a_guest_sees_the_films(room, fake):
    status, answer = room.connect(fake)
    assert status == 200
    assert answer["servers"] == [{"id": answer["servers"][0]["id"], "kind": fake.kind,
                                  "name": fake.said["info"]["ServerName"], "address": f"http://{fake.address}"}]
    recorded = [row["Name"] for row in fake.said["latest"]["Items"]]
    (part,) = room.films(list="latest")
    assert [film["title"] for film in part["films"]] == recorded and not part["more"]
    (found,) = room.films(q="tears")
    assert (found["films"][0]["title"], found["films"][0]["year"]) == ("Tears of Steel", 2012)
    assert round(found["films"][0]["duration"]) == 734


def test_a_show_opens_to_its_episodes(room, jellyfin):
    server = room.connect(jellyfin)[1]["servers"][0]["id"]
    show = next(film for film in room.films(list="everything")[0]["films"] if film["kind"] == "show")
    (part,) = room.films(server=server, show=show["id"])
    assert [(film["season"], film["episode"]) for film in part["films"]] == [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)]
    assert {film["show"] for film in part["films"]} == {show["title"]}


def test_a_guest_picks_a_film_and_steers_it(room, fake, server):
    (app,) = room.ask("/api/servers/players", {"server": server})[1]["players"]
    assert app["id"] == fake.app and not app["busy"] and "playing" not in app
    status, answer = room.play(server, fake, film=fake.film, value=300)
    assert (status, answer["message"]) == (202, f"Sent to {app['name']}.")
    (app,) = room.ask("/api/servers/players", {"server": server})[1]["players"]
    assert app["playing"]["title"] == "Tears of Steel" and 300 < app["playing"]["position"] < 310
    for action, value in (("pause", None), ("seek", 400), ("resume", None), ("stop", None)):
        assert room.play(server, fake, action=action, value=value)[0] == 202
    assert fake.told() == [
        ("Playing", {"playCommand": "PlayNow", "itemIds": fake.film, "startPositionTicks": "3000000000"}),
        ("Playing/Pause", {}), ("Playing/Seek", {"seekPositionTicks": "4000000000"}), ("Playing/Unpause", {}),
        ("Playing/Stop", {})]


def test_a_film_carries_on_where_the_household_stopped(room, jellyfin):
    server = room.connect(jellyfin)[1]["servers"][0]["id"]
    row = json.loads(json.dumps(jellyfin.said["film"]))
    row["Items"][0]["UserData"]["PlaybackPositionTicks"] = 1_200_000_000
    jellyfin.said = {**jellyfin.said, "film": row}
    room.play(server, jellyfin, film=jellyfin.film)
    room.play(server, jellyfin, film=jellyfin.film, value=0)
    assert [query["startPositionTicks"] for _path, query in jellyfin.told()] == ["1200000000", "0"]


def test_what_the_household_watches_by_itself_is_left_alone(room, fake, server):
    fake.state = "playing"
    (app,) = room.ask("/api/servers/players", {"server": server})[1]["players"]
    assert app["busy"] and "playing" not in app             # not what it is, either
    assert room.play(server, fake, action="stop")[0] == 409
    assert room.play(server, fake, film=fake.film)[0] == 409
    assert fake.told() == []
    assert room.play(server, fake, film=fake.film, replace=True)[0] == 202


def test_the_room_lets_go_once_the_app_moves_on(room, fake, server):
    room.play(server, fake, film=fake.film)
    room.ask("/api/servers/players", {"server": server})
    fake.state = "idle"                                      # stopped with the TV's own remote
    assert "playing" not in room.ask("/api/servers/players", {"server": server})[1]["players"][0]
    fake.state = "playing"                                   # and started again by hand
    assert room.play(server, fake, action="pause")[0] == 409


@pytest.mark.parametrize("body", [
    {"film": "../../System/Shutdown"}, {"film": "a?b=c"}, {"player": "x/../y"}, {"player": 5, "film": "1"},
    {"action": "Mute"}, {"action": "seek"}, {"action": "seek", "value": -1}, {"film": "1", "value": True}])
def test_nothing_strange_reaches_the_server(room, fake, server, body):
    before = len(fake.asked)
    assert room.play(server, fake, **body)[0] == 400
    assert len(fake.asked) == before


def test_an_item_that_is_no_film_does_not_start(room, fake, server):
    assert room.play(server, fake, film="abc123")[0] == 404
    assert fake.told() == []


def test_the_sign_in_is_kept_private(room, fake, caplog):
    caplog.set_level(logging.DEBUG)
    server = room.connect(fake)[1]["servers"][0]["id"]
    room.films(list="everything")
    room.ask("/api/servers/players", {"server": server})
    room.play(server, fake, film=fake.film)
    room.ask("/api/settings/servers", {"op": "list"}, room.host)
    assert TOKEN in room.path.read_text() and PASSWORD not in room.path.read_text()
    if os.name == "posix":
        assert room.path.stat().st_mode & 0o777 == 0o600
    everything = b"".join(room.replies).decode() + caplog.text + repr(room.service.servers())
    assert TOKEN not in everything and PASSWORD not in everything
    guests = json.dumps([room.films(list="latest"), room.ask("/api/servers/players", {"server": server})])
    assert fake.address not in guests
    assert not [path for _m, path, query, _h, _b in fake.asked if TOKEN in path + json.dumps(query)]


def test_a_guest_cannot_connect_or_remove_a_server(room, fake, server):
    for body in ({"op": "list"}, {"op": "add", "address": fake.address, "name": "host", "password": PASSWORD},
                 {"op": "code", "address": fake.address}, {"op": "remove", "server": server}):
        assert room.ask("/api/settings/servers", body)[0] == 403
    assert [one.id for one in room.service.servers()] == [server]


def test_the_connection_outlives_a_restart_and_removing_it_signs_out(room, fake, server):
    room.service = room.rig.server.media_servers = room.fresh()
    assert [part["id"] for part in room.films(list="latest")] == [server]
    assert room.ask("/api/settings/servers", {"op": "remove", "server": server}, room.host)[1]["servers"] == []
    until(lambda: fake.signed_out)
    assert TOKEN not in room.path.read_text()
    assert room.ask("/api/servers/players", {"server": server})[0] == 404


def test_a_wrong_password_connects_nothing(room, fake):
    status, answer = room.connect(fake, password="wrong")
    assert (status, answer["error"]) == (400, "That name and password did not match.")
    assert room.service.servers() == [] and not room.path.exists()


def test_quick_connect_needs_no_password(room, jellyfin):
    status, answer = room.ask("/api/settings/servers", {"op": "code", "address": jellyfin.address}, room.host)
    assert status == 200 and answer["code"] == jellyfin.said["quick_start"]["Code"]
    check = {"op": "check", "ticket": answer["ticket"]}
    assert room.ask("/api/settings/servers", check, room.host)[1]["connected"] is False
    jellyfin.code_typed = True
    done = room.ask("/api/settings/servers", check, room.host)[1]
    assert done["connected"] is True and len(done["servers"]) == 1
    assert jellyfin.said["quick_start"]["Secret"] not in b"".join(room.replies).decode()


def test_quick_connect_says_so_where_there_is_none(room):
    emby = FakeServer("emby")
    try:
        status, answer = room.ask("/api/settings/servers", {"op": "code", "address": emby.address}, room.host)
        assert status == 502 and "name and password" in answer["error"]
    finally:
        emby.close()


def test_a_picture_comes_through_the_room(room, jellyfin):
    server = room.connect(jellyfin)[1]["servers"][0]["id"]
    status, raw, headers = room.poster(server, jellyfin.film)
    assert (status, raw, headers["Content-Type"]) == (200, JPEG, "image/jpeg")
    before = len(jellyfin.asked)
    assert room.poster(server, jellyfin.film)[0] == 200 and len(jellyfin.asked) == before
    assert room.poster(server, "..%2F..%2FUsers")[0] == 400
    assert room.rig.request("GET", f"/api/libraries/servers/poster?server={server}&film={jellyfin.film}")[0] == 401


def test_a_page_dressed_as_a_picture_is_not_passed_on(room, jellyfin):
    server = room.connect(jellyfin)[1]["servers"][0]["id"]
    jellyfin.odd = lambda handler: handler.reply(200, b"<html>", **{"Content-Type": "image/jpeg"}) or True
    assert room.poster(server, jellyfin.film)[0] == 404


@pytest.mark.parametrize(("typed", "meant"), [
    ("http://192.168.1.20:8096/web/index.html#/home.html?a=1", "http://192.168.1.20:8096"),
    ("http://192.168.1.20:8096/web/", "http://192.168.1.20:8096"),
    ("192.168.1.20:8096/jellyfin/web/#/login.html", "http://192.168.1.20:8096/jellyfin"),
    ("http://192.168.1.20:32400/web/index.html#!/", "http://192.168.1.20:32400"),
    ("http://web/", "http://web:80"), ("192.168.1.20/webmedia", "http://192.168.1.20:8096/webmedia")])
def test_the_address_may_be_copied_from_the_servers_web_page(typed, meant):
    assert web.address(typed, 8096) == meant


@pytest.mark.parametrize("typed", ["8.8.8.8", "http://169.254.169.254", "https://192.168.1.2", "ftp://192.168.1.2",
                                   "http://user:secret@127.0.0.1", "", "127.0.0.1/?a", "127.0.0.1/\u00e9", "file:///etc/passwd"])
def test_only_addresses_in_the_home_are_accepted(room, jellyfin, typed):
    status, answer = room.connect(jellyfin, address=typed or " ")
    assert status == 400 and answer["error"]
    assert jellyfin.asked == []


def test_a_redirect_is_never_followed(room, jellyfin):
    elsewhere = FakeServer()
    try:
        server = room.connect(jellyfin)[1]["servers"][0]["id"]
        jellyfin.odd = lambda handler: handler.reply(
            302, **{"Location": f"http://{elsewhere.address}{handler.path}"}) or True
        assert "error" in room.films(list="latest")[0]
        assert room.play(server, jellyfin, film=jellyfin.film)[0] == 502
        assert room.connect(jellyfin)[0] == 502
        assert elsewhere.asked == []
    finally:
        elsewhere.close()


def test_an_endless_answer_is_cut_off(monkeypatch, jellyfin):
    monkeypatch.setattr(web, "MAX_JSON", 1000)
    jellyfin.odd = lambda handler: handler.reply(200, b"[" + b"1," * 5000) or True
    with pytest.raises(web.ServerError, match="too large"):
        web.call(f"http://{jellyfin.address}", "GET", "/", limit=web.MAX_JSON)


@pytest.mark.parametrize("opening", [b"HTTP/1.1 200 OK\r\nX-Slow: ",
                                     b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"])
def test_an_answer_that_only_trickles_in_ends_on_time(jellyfin, opening):
    def trickle(handler):
        handler.wfile.write(opening)
        while not jellyfin.released.wait(0.05):
            try:
                handler.wfile.write(b"0")
            except OSError:
                break
        return True
    jellyfin.odd = trickle
    began = time.monotonic()
    with pytest.raises(web.ServerError) as refused:
        web.call(f"http://{jellyfin.address}", "GET", "/", timeout=0.5)
    assert refused.value.down and time.monotonic() - began < 2.0


@pytest.mark.parametrize("row", [{"Type": ["Movie"], "type": ["movie"], "Id": "1", "ratingKey": "1"}, [], None, 7])
def test_a_row_of_a_strange_shape_is_left_out(row):
    assert media_servers.media_servers_jellyfin._film(row) is None
    assert media_servers.media_servers_plex._film(row) is None


def test_a_silent_server_is_left_alone_and_the_room_goes_on(room, jellyfin, monkeypatch):
    other = FakeServer("emby")
    try:
        room.connect(jellyfin)
        room.connect(other)
        jellyfin.odd = lambda _handler: jellyfin.released.wait(30)
        monkeypatch.setattr(media_servers, "DEADLINE", 0.5)
        silent, well = room.films(list="latest")
        assert silent["error"] and not silent["films"]
        assert well["films"] and "error" not in well         # the other server's films still come
        asked, began = len(jellyfin.asked), time.monotonic()
        assert "asks it again in 20 seconds." in room.films(list="latest")[0]["error"]
        room.now += media_servers.REST - 0.5
        assert "asks it again in 1 second." in room.films(list="latest")[0]["error"]
        assert len(jellyfin.asked) == asked and time.monotonic() - began < 0.5
        cookie, _csrf = room.guest
        assert room.rig.request("GET", "/api/status", cookie=cookie)[0] == 200
        jellyfin.odd = None
        room.now += 1
        assert room.films(list="latest")[0]["films"]         # and it is asked again later
    finally:
        other.close()


def test_a_server_that_went_away_says_so(room, jellyfin):
    room.connect(jellyfin)
    jellyfin.close()
    assert "not answering" in room.films(list="latest")[0]["error"]


def test_a_room_without_servers_asks_nobody(room):
    assert room.films(list="latest") == []
    assert not room.path.exists()


def test_a_damaged_file_connects_nothing(room):
    room.path.write_text('{"servers": [{"id": "x"}, 5, {"id":"a","kind":"other","name":"","base":"","user":"",'
                         '"device":"","token":""}]}')
    assert room.fresh().servers() == []


@pytest.fixture
def names(monkeypatch):
    """``use(first, second)``: what films.home.arpa leads to at each look-up; the last one stays.

    Whatever the code under test does, nothing but loopback is ever dialled.
    """
    real, connect = socket.getaddrinfo, socket.create_connection
    left, dialled = [], []

    def look_up(host, port, *args, **options):
        if host != "films.home.arpa":
            return real(host, port, *args, **options)
        found = left.pop(0) if len(left) > 1 else left[0]
        return [(socket.AF_INET6 if ":" in one else socket.AF_INET, socket.SOCK_STREAM, 6, "", (one, port))
                for one in found.split()]

    def dial(address, *args, **options):
        dialled.append(address[0])
        if address[0] not in ("127.0.0.1", "::1"):
            raise ConnectionRefusedError
        return connect(address, *args, **options)

    def use(*found):
        left[:] = found
        return left, dialled
    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    monkeypatch.setattr(socket, "create_connection", dial)
    return use


def test_the_address_that_was_checked_is_the_one_connected_to(names, jellyfin):
    left, dialled = names("127.0.0.1", "8.8.8.8")
    port = jellyfin.address.rpartition(":")[2]
    assert web.call(f"http://films.home.arpa:{port}", "GET", "/System/Info/Public")
    assert left == ["8.8.8.8"] and dialled == ["127.0.0.1"]     # one look-up, by the check itself
    assert jellyfin.asked[-1][3]["Host"] == f"films.home.arpa:{port}"
    with pytest.raises(web.ServerError, match="not on your home network"):
        web.call(f"http://films.home.arpa:{port}", "GET", "/System/Info/Public")
    assert dialled == ["127.0.0.1"] and len(jellyfin.asked) == 1


def test_a_name_with_an_address_the_server_does_not_use_still_works(names, jellyfin):
    _left, dialled = names("fd00::5 127.0.0.1")
    port = jellyfin.address.rpartition(":")[2]
    assert web.call(f"http://films.home.arpa:{port}", "GET", "/System/Info/Public")
    assert dialled == ["fd00::5", "127.0.0.1"]


@pytest.mark.parametrize("found", ["8.8.8.8", "169.254.169.254", "2606:4700::1", "::ffff:8.8.8.8", "192.168.1.5 8.8.8.8",
                                   "0.0.0.0", "224.0.0.1", "64:ff9b::808:808"])
def test_a_name_that_leads_out_of_the_home_is_not_contacted(names, found):
    _left, dialled = names(found)
    with pytest.raises(web.ServerError, match="not on your home network"):
        web.call("http://films.home.arpa:8096", "GET", "/")
    assert dialled == []


@pytest.mark.skipif(not socket.has_ipv6, reason="no IPv6 here")
def test_a_server_on_this_computer_answers_over_ipv6(room):
    try:
        fake = FakeServer(host="::1")
    except OSError:
        pytest.skip("no IPv6 loopback here")
    try:
        status, answer = room.connect(fake)
        assert status == 200 and answer["servers"][0]["address"] == f"http://{fake.address}"
        assert room.films(list="latest")[0]["films"]
    finally:
        fake.close()


def test_a_changed_password_asks_the_host_to_sign_in_again(room, jellyfin):
    server = room.connect(jellyfin)[1]["servers"][0]["id"]
    jellyfin.odd = lambda handler: handler.reply(401) or True
    assert "sign in" in room.films(list="latest")[0]["error"]
    status, answer = room.ask("/api/servers/players", {"server": server})
    assert status == 502 and "sign in" in answer["error"]            # never a 401: the guest's session is fine
    jellyfin.odd = None
    assert room.connect(jellyfin)[1]["servers"][0]["id"] == server   # the same server, not a second one
    until(lambda: jellyfin.signed_out)                               # and the first sign-in is not left behind
    assert room.films(list="latest")[0]["films"]


# -- Plex --------------------------------------------------------------------------------------------
@pytest.fixture
def plex():
    made = FakePlex()
    yield made
    made.close()


def join(room, plex, **more):
    return room.ask("/api/settings/servers", {"op": "add", "address": plex.address, **plex.signing_in, **more}, room.host)


@pytest.mark.parametrize("lets_in", [False, True])
def test_a_plex_server_is_connected_with_a_token_or_lets_the_room_in(room, plex, lets_in):
    plex.lets_in = lets_in
    status, answer = join(room, plex)
    (row,) = answer["servers"]
    assert status == 200 and (row["name"], row["kind"], row["address"]) == ("Home films", "plex", "http://" + plex.address)
    assert all(headers.get("X-Plex-Token", "") == ("" if lets_in or path == "/identity" else plex.TOKEN)
               and plex.TOKEN not in str(query) for _m, path, query, headers, _b in plex.asked)
    assert plex.TOKEN not in str(answer)


def test_a_plex_token_that_is_wrong_missing_or_no_token_connects_nothing(room, plex):
    for token, said in (("another", "did not accept"), ("", "wants a token"), ("a\nb", "not a Plex token"), (7, "Paste")):
        status, answer = join(room, plex, password=token)
        assert status == 400 and said in answer["error"]
    assert room.fresh().servers() == []


@pytest.mark.parametrize("asked", ["plex as jellyfin", "jellyfin as plex"])
def test_the_wrong_kind_of_server_connects_nothing(room, plex, jellyfin, asked):
    if asked == "plex as jellyfin":
        status, answer = room.ask("/api/settings/servers", {"op": "add", "address": plex.address, "name": "host",
                                                            "password": PASSWORD}, room.host)
    else:
        status, answer = join(room, plex, address=jellyfin.address)
    assert status == 502 and "Plex" in answer["error"] and room.fresh().servers() == []


def test_a_guest_finds_and_lists_what_plex_has(room, plex):
    server = join(room, plex)[1]["servers"][0]["id"]
    (part,) = room.films(list="latest")
    assert [film["title"] for film in part["films"]][:4] == ["Amélie Près", "Sample Film", "Sample Film", "Tears of Steel"]
    (part,) = room.films(list="unfinished")
    assert [(film["title"], film["position"], film["show"]) for film in part["films"]] == [
        ("Episode 1", 70, "Test Show"), ("Amélie Près", 300, "")]
    (part,) = room.films(list="everything")
    show = part["films"][-1]
    assert (show["kind"], show["title"], part["more"]) == ("show", "Test Show", False)
    (part,) = room.films(server=server, show=show["id"])
    assert [(film["show"], film["season"], film["episode"]) for film in part["films"]] == [
        ("Test Show", 1, number) for number in (1, 2, 3)]
    (part,) = room.films(q="steel")
    assert [(film["title"], film["year"], round(film["duration"])) for film in part["films"]] == [("Tears of Steel", 2012, 734)]
    assert room.films(q="steel", offset=12)[0]["films"] == []


def test_a_long_plex_list_comes_in_pages(room, plex, monkeypatch):
    join(room, plex)
    monkeypatch.setattr(media_servers, "PAGE", 4)
    pages = [room.films(list="everything", offset=offset)[0] for offset in (0, 4, 8)]
    assert [(len(page["films"]), page["more"]) for page in pages] == [(4, True), (4, True), (1, False)]


def test_a_plex_picture_comes_through_the_room(room, plex):
    server = join(room, plex)[1]["servers"][0]["id"]
    status, raw, headers = room.poster(server, plex.film)
    assert (status, raw, headers["Content-Type"]) == (200, JPEG, "image/jpeg")
    assert room.poster(server, "onDeck")[0] == 400
    assert plex.TOKEN not in json.dumps([query for _m, _p, query, _h, _b in plex.asked])


def test_plex_has_no_apps_to_send_a_film_to(room, plex):
    server = join(room, plex)[1]["servers"][0]["id"]
    assert room.ask("/api/servers/players", {"server": server}) == (200, {"ok": True, "players": []})
    status, answer = room.ask("/api/servers/play", {"server": server, "film": plex.film, "player": "tv"})
    assert status == 409 and not plex.heard()


def test_a_plex_film_in_two_files_or_of_an_unknown_kind_is_refused(room, plex, monkeypatch):
    server = join(room, plex)[1]["servers"][0]["id"]
    first = plex.row["Media"][0]
    odd = [{**first, "Part": first["Part"] * 2}, {**first, "Part": [{**first["Part"][0], "container": "iso"}]},
           {**first, "Part": [{**first["Part"][0], "key": "/library/sections"}]}, {"Part": None}, None]
    monkeypatch.setitem(plex.row, "Media", odd)
    status, answer = room.ask("/api/servers/queue", {"server": server, "film": plex.film})
    assert status == 415 and "Plex app" in answer["error"]
    monkeypatch.setitem(plex.row, "Media", [*odd, first])     # another version of it is one good file
    copy = room.service.copy(server, plex.film)
    assert copy.part == plex.film_path and copy.suffix == ".mov"


def test_removing_a_plex_server_leaves_the_hosts_own_sign_in_alone(room, plex):
    server = join(room, plex)[1]["servers"][0]["id"]
    before = len(plex.asked)
    assert room.ask("/api/settings/servers", {"op": "remove", "server": server}, room.host)[1]["servers"] == []
    room.runtime.shutdown()
    assert len(plex.asked) == before and plex.TOKEN not in room.path.read_text()
