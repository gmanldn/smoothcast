"""TV apps: listener, routing, sign-in and saved state, over real loopback sockets."""
import http.client
import json
import sqlite3
import threading
from types import SimpleNamespace

import pytest

import tv_apps_http as web
from tv_apps_auth import Auth
from tv_apps_store import Play, Store

PIN = "482915"


@pytest.fixture
def store(tmp_path):
    made = Store(tmp_path / "state" / "tv-apps.sqlite3")
    yield made
    made.close()


@pytest.fixture
def room(store, tmp_path):
    film = tmp_path / "film.mp4"
    film.write_bytes(bytes(range(256)) * 40)
    table = web.Router()

    @table.route("POST", "/Users/AuthenticateByName", auth=False)
    def sign_in(service, request):
        body = request.json()
        token, session = service.auth.sign_in(request, body.get("Username"), body.get("Pw"))
        return web.reply({"AccessToken": token, "User": session.user.name})

    @table.route("GET", "/Users/Me")
    def me(_service, request):
        return web.reply({"Name": request.session.user.name, "Device": request.session.device})

    @table.route("GET", "/Videos/{id}/stream.{container}")
    def stream(_service, request):
        return web.Response(content_type="video/" + request.args["container"], file=film)

    @table.route("GET", "/Boom")
    def boom(_service, _request):
        raise ValueError("private detail")

    @table.route("GET", "/Lines")
    def lines(_service, _request):
        return web.Response(chunks=iter([b"one", b"", b"two"]))

    rules = SimpleNamespace(pin_required=True)
    service = SimpleNamespace(auth=Auth(store, lambda _client, pin: pin == PIN, lambda: rules.pin_required))
    server = web.TvAppsServer(("127.0.0.1", 0), table, service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def call(method, path, *, headers=None, body=None):
        link = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            link.request(method, path, None if body is None else json.dumps(body), headers or {})
            answer = link.getresponse()
            return answer.status, dict(answer.getheaders()), answer.read()
        finally:
            link.close()

    yield SimpleNamespace(call=call, auth=service.auth, film=film, rules=rules)
    server.shutdown()
    server.server_close()
    thread.join(5)


def app(token="", device="tv-1"):
    return {"Authorization": f'MediaBrowser Client="Jellyfin%20Roku", Device="Den", DeviceId="{device}", '
                             f'Version="3.0", Token="{token}"'}


def signed_in(room, **kw):
    status, _, body = room.call("POST", "/Users/AuthenticateByName", headers=app(**kw),
                                body={"Username": "Ana", "Pw": PIN})
    assert status == 200
    return json.loads(body)["AccessToken"]


def test_the_house_pin_signs_an_app_in_and_a_wrong_one_does_not(room):
    status, _, _ = room.call("POST", "/Users/AuthenticateByName", headers=app(),
                             body={"Username": "Ana", "Pw": "000000"})
    assert status == 401
    token = signed_in(room)
    assert json.loads(room.call("GET", "/Users/Me", headers=app(token))[2]) == {"Name": "Ana", "Device": "Den"}
    assert room.call("GET", "/Users/Me", headers=app("0" * 32))[0] == 401
    assert room.call("GET", "/Users/Me")[0] == 401


def test_paths_ignore_case_and_old_prefixes_and_accept_a_query_token(room):
    token = signed_in(room)
    for path in ("/users/me", "/emby/Users/Me", "/mediabrowser/USERS/ME", "//Users//Me"):
        assert room.call("GET", f"{path}?API_KEY={token}")[0] == 200, path
    assert room.call("GET", f"/Users/Me/Extra?api_key={token}")[0] == 404


@pytest.mark.parametrize(("asked", "status", "span", "length"), [
    ("bytes=0-9", 206, "bytes 0-9/10240", 10), ("bytes=10200-", 206, "bytes 10200-10239/10240", 40),
    ("bytes=-5", 206, "bytes 10235-10239/10240", 5), ("bytes=5-99999", 206, "bytes 5-10239/10240", 10235),
    ("bytes=10240-", 416, "bytes */10240", 0), ("lines=1-2", 200, None, 10240)])
def test_video_ranges_match_http(room, asked, status, span, length):
    got, headers, body = room.call("GET", f"/Videos/x/stream.mp4?api_key={signed_in(room)}",
                                   headers={"Range": asked})
    assert (got, headers.get("Content-Range"), len(body)) == (status, span, length)
    if status == 206:
        start = int(span.split()[1].split("-")[0])
        assert body == room.film.read_bytes()[start:start + length]


def test_a_failing_handler_says_nothing_private_and_chunks_arrive_whole(room):
    token = signed_in(room)
    status, _, body = room.call("GET", f"/Boom?api_key={token}")
    assert (status, body) == (500, b"")
    assert room.call("GET", f"/Lines?api_key={token}")[2] == b"onetwo"


@pytest.mark.parametrize(("host", "allowed"), [
    ("192.168.1.20:8096", True), ("[::1]:8096", True), ("localhost", True), ("den-pc.local:8096", True),
    ("evil.example.com", False), ("8.8.8.8", False), ("", False), ("a b", False)])
def test_only_home_addresses_are_served(room, host, allowed):
    assert web.host_allowed(host) is allowed
    if not allowed and host:
        assert room.call("GET", "/Users/Me", headers={"Host": host})[0] == 403


@pytest.mark.parametrize(("origin", "pin", "status"), [
    (None, "", 200), ("http://192.168.1.20:8096", "", 200),          # a native app, our own page
    ("https://evil.example.com", PIN, 403),                          # a website, even one that knows the PIN
    ("null", "", 401), ("file://", "", 401), ("null", PIN, 200)])    # could be either: the PIN decides
def test_a_website_cannot_walk_into_a_room_without_a_pin(room, origin, pin, status):
    room.rules.pin_required = False
    headers = app() | ({"Origin": origin} if origin else {})
    assert room.call("POST", "/Users/AuthenticateByName", headers=headers,
                     body={"Username": "Ana", "Pw": pin})[0] == status


def test_signing_everyone_out_ends_every_app(room):
    token, told = signed_in(room), []
    room.auth.on_revoke.append(lambda: told.append(1))
    room.auth.revoke_all()
    assert room.call("GET", "/Users/Me", headers=app(token))[0] == 401
    assert told == [1]


def test_an_app_may_leave_the_quotes_out_of_its_sign_in_header():
    """What Kodi's add-on sends."""
    raw = "MediaBrowser Client=Kodi, Device=Kodi%20%28den%29, DeviceId=ab-1, Version=2.2.0%2Bpy3, Token=c0de"
    assert web.Request("GET", "/", {}, {"authorization": raw}, b"", "127.0.0.1").app() == {
        "client": "Kodi", "device": "Kodi (den)", "deviceid": "ab-1", "version": "2.2.0+py3", "token": "c0de"}


def test_plus_signs_in_a_sign_in_header_are_spaces():
    """What Android TV sends for its name."""
    raw = 'MediaBrowser Client="Jellyfin+for+Android+TV", Device="Den%2B+TV"'
    app = web.Request("GET", "/", {}, {"authorization": raw}, b"", "127.0.0.1").app()
    assert (app["client"], app["device"]) == ("Jellyfin for Android TV", "Den+ TV")


def test_signing_in_again_on_one_tv_replaces_only_that_tvs_token(room):
    den, kitchen = signed_in(room, device="den"), signed_in(room, device="kitchen")
    again = signed_in(room, device="den")
    assert [room.call("GET", "/Users/Me", headers=app(t))[0] for t in (den, kitchen, again)] == [401, 200, 200]


def test_a_place_in_a_film_survives_a_restart_and_tokens_are_not_stored_plainly(tmp_path):
    path = tmp_path / "tv.sqlite3"
    first = Store(path)
    ana = first.ensure_user("Ana")
    first.add_token("secret-token", ana.id, {"deviceid": "d"})
    first.update_play(ana.id, "film", position=61.5, count=1)
    first.close()
    assert b"secret-token" not in path.read_bytes()
    second = Store(path)
    assert second.ensure_user("ANA").id == ana.id
    assert second.play(ana.id, "film") == Play("film", 61.5, count=1)
    assert second.token("secret-token")["user_id"] == ana.id
    second.close()


def test_an_import_that_fails_part_way_changes_nothing(store):
    ana = store.ensure_user("Ana")
    with pytest.raises(sqlite3.IntegrityError):
        store.put_plays(ana.id, [Play("one", 5.0), Play(None, 5.0)])
    assert store.plays(ana.id) == {}


def test_a_transaction_lands_whole_or_not_at_all_and_keeps_others_out(store, tmp_path):
    ana = store.ensure_user("Ana")
    mark = "INSERT INTO plays(user_id,item,position) VALUES (?,?,?)"
    with pytest.raises(sqlite3.IntegrityError), store.transaction() as db:
        db.execute(mark, (ana.id, "one", 5.0))
        db.execute(mark, (ana.id, "one", 6.0))
    assert store.plays(ana.id) == {}
    path = store._db.execute("PRAGMA database_list").fetchone()[2]
    other = sqlite3.connect(path, timeout=0)
    try:
        with store.transaction() as db:
            db.execute(mark, (ana.id, "one", 5.0))
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("DELETE FROM plays")
        assert other.execute("SELECT position FROM plays").fetchall() == [(5.0,)]
    finally:
        other.close()
