"""TV apps: signing a TV in by a code that somebody in the room types."""
import http.client
import json
from types import SimpleNamespace

import pytest
import tv_apps_client

import tv_apps_quickconnect as quick
from test_room_conformance import RoomHarness
from tv_apps_http import HttpError

TV = {"client": "Jellyfin Roku", "device": "Den", "deviceid": "tv-1", "version": "3", "token": ""}


@pytest.fixture
def house(tmp_path):
    made = tv_apps_client.House(tmp_path, {"Film": 600})
    yield made
    made.close()


def call(house, method, path, body=None, **app):
    told = {"Client": "Jellyfin Roku", "Device": "Den", "DeviceId": "tv-1", "Version": "3", **app}
    link = http.client.HTTPConnection("127.0.0.1", house.port, timeout=10)
    link.request(method, path, None if body is None else json.dumps(body),
                 {"Authorization": "MediaBrowser " + ", ".join(f'{k}="{v}"' for k, v in told.items())})
    answer = link.getresponse()
    data = answer.read()
    link.close()
    return answer.status, json.loads(data) if data[:1] in (b"{", b"[", b"t") else data


def test_a_code_typed_in_the_room_signs_the_tv_in_once(house):
    codes = house.service.sessions.quick_connect
    assert call(house, "GET", "/QuickConnect/Enabled") == (200, True)
    status, asked = call(house, "POST", "/QuickConnect/Initiate")
    assert status == 200 and len(asked["Code"]) == 6 and asked["Code"].isdigit() and not asked["Authenticated"]
    assert (asked["DeviceName"], asked["AppName"], asked["DeviceId"]) == ("Den", "Jellyfin Roku", "tv-1")
    connect, enter = "/QuickConnect/Connect?secret=" + asked["Secret"], "/Users/AuthenticateWithQuickConnect"
    assert call(house, "GET", connect)[1]["Authenticated"] is False
    assert call(house, "POST", enter, {"Secret": asked["Secret"]})[0] == 404
    waiting = codes.pending()
    assert [(w["device"], w["app"]) for w in waiting] == [("Den", "Jellyfin Roku")]
    assert asked["Code"] not in str(waiting)
    assert codes.approve(f" {asked['Code'][:3]} {asked['Code'][3:]}", "Ana") == {
        "device": "Den", "app": "Jellyfin Roku", "name": "Ana"}
    assert codes.pending() == [] and call(house, "GET", connect)[1]["Authenticated"] is True
    status, done = call(house, "POST", enter, {"secret": asked["Secret"]})
    assert (status, done["User"]["Name"]) == (200, "Ana")
    assert call(house, "GET", "/Sessions", Token=done["AccessToken"])[1][0]["DeviceName"] == "Den"
    assert call(house, "POST", enter, {"Secret": asked["Secret"]})[0] == 404


def test_a_tv_cannot_approve_itself_and_an_app_cannot_approve_for_the_room(house):
    _, asked = call(house, "POST", "/QuickConnect/Initiate")
    path = "/QuickConnect/Authorize?code=" + asked["Code"]
    assert call(house, "POST", path)[0] == 401
    assert house.app().call("POST", path)[0] == 403
    assert not house.service.sessions.quick_connect.look(asked["Secret"]).name


def test_signing_everyone_out_also_forgets_an_approval_not_used_yet(house):
    codes = house.service.sessions.quick_connect
    _, asked = call(house, "POST", "/QuickConnect/Initiate")
    codes.approve(asked["Code"], "Ana")
    house.service.auth.revoke_all()
    assert call(house, "POST", "/Users/AuthenticateWithQuickConnect", {"Secret": asked["Secret"]})[0] == 404


@pytest.mark.parametrize(("path", "status"), [
    ("/QuickConnect/Connect", 400), ("/QuickConnect/Connect?secret=abc", 404)])
def test_an_unknown_request_is_refused_like_the_reference_server(house, path, status):
    assert call(house, "GET", path)[0] == status
    assert call(house, "POST", "/QuickConnect/Initiate", DeviceId="")[0] == 400


def test_codes_run_out_guesses_are_limited_and_the_list_is_bounded():
    clock = [0.0]
    codes = quick.QuickConnect(clock=lambda: clock[0])
    first = codes.ask(TV, "10.0.0.5")
    again = codes.ask(TV, "10.0.0.5")                       # the same TV asking again has one code, not two
    assert codes.look(first.secret) is None and len(codes.pending()) == 1
    wrong = "000000" if again.code != "000000" else "111111"
    for _ in range(quick.WRONG_CODES):
        with pytest.raises(quick.Refused, match="No TV is showing"):
            codes.approve(wrong, "Ana")
    with pytest.raises(quick.Refused, match="Too many wrong codes"):
        codes.approve(again.code, "Ana")
    clock[0] = quick.WRONG_WINDOW + 1
    with pytest.raises(quick.Refused, match="Type a name"):
        codes.approve(again.code, "  ")
    codes.approve(again.code, "Ana")
    clock[0] += quick.LASTS + 1
    assert codes.take(again.secret) is None
    for number in range(quick.MAX_EACH):
        codes.ask({**TV, "deviceid": str(number)}, "10.0.0.5")
    with pytest.raises(HttpError) as refused:
        codes.ask({**TV, "deviceid": "x"}, "10.0.0.5")
    assert refused.value.status == 429 and codes.ask(TV, "10.0.0.6").code


ROOM_CODES = "/api/screens/quick-connect"


@pytest.fixture
def room():
    made = RoomHarness(count=1)
    yield made
    made.close()


def test_a_guest_types_the_code_in_the_room_and_the_tv_is_theirs(room, house):
    codes = house.service.sessions.quick_connect
    ana, bo = room.login("Ana"), room.login("Bo")
    room.server.tv_apps = house.service
    asked = codes.ask(TV, "10.0.0.5")
    status, seen, _ = room.request("GET", ROOM_CODES, cookie=bo.cookie)
    assert (status, seen["on"], [w["device"] for w in seen["waiting"]]) == (200, True, ["Den"])
    assert asked.code not in json.dumps(seen)
    assert seen["address"] is None, "a room only on this computer has no address for a TV"

    typed = {"code": asked.code, "name": "Ana"}             # a name in the request is not who asked
    assert room.request("POST", ROOM_CODES, typed)[0] == 401
    assert room.request("POST", ROOM_CODES, typed, cookie=bo.cookie)[0] == 403
    assert room.request("GET", ROOM_CODES)[0] == 401
    assert not codes.look(asked.secret).name
    status, done, _ = room.request("POST", ROOM_CODES, typed, cookie=bo.cookie, csrf=bo.csrf)
    assert (status, done) == (200, {"ok": True, "device": "Den", "app": "Jellyfin Roku", "name": "Bo"})
    assert codes.take(asked.secret).name == "Bo"

    status, refused, _ = room.request("POST", ROOM_CODES, {"code": "x"}, cookie=ana.cookie, csrf=ana.csrf)
    assert status == 404 and refused["error"].startswith("No TV is showing that code")


def test_a_room_without_tv_apps_says_so(room):
    ana = room.login("Ana")
    assert room.request("GET", ROOM_CODES, cookie=ana.cookie)[1] == {"ok": True, "on": False, "waiting": []}
    assert room.request("POST", ROOM_CODES, {"code": "123456"}, cookie=ana.cookie, csrf=ana.csrf)[0] == 404


def test_the_room_says_why_apps_cannot_come_in_or_see_nothing(room, house):
    ana = room.login("Ana")
    room.server.tv_apps_trouble = "Port 8096 is taken."
    assert room.request("GET", ROOM_CODES, cookie=ana.cookie)[1]["trouble"] == "Port 8096 is taken."
    room.server.tv_apps = house.service
    for folders in ([], ["/films"]):
        house.service._indexer = lambda shared=folders: SimpleNamespace(shared_roots=lambda: shared)
        assert room.request("GET", ROOM_CODES, cookie=ana.cookie)[1]["empty"] is not bool(folders)
