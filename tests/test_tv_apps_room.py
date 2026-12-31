"""TV apps: a guest picks a film in the room and it plays on a Jellyfin app, over real loopback connections."""
import dataclasses
import time

import pytest
import tv_apps_client
from test_room_conformance import RoomHarness

import media_index
import portal
import portal_screens
import tv_apps_library
import tv_apps_room

SECOND = 10_000_000


class Room(RoomHarness):
    """A room whose queue is real files; only the ones in ``shared`` are in the library."""

    def __init__(self, folder, house, shared, private=()):
        super().__init__(count=0)
        self.house, self.films, self.asked = house, {}, []
        self.files = {}
        for name in (*shared, *private):
            path = folder / name
            path.write_bytes(name.encode() * 50)
            self.files[name] = path
            if name in shared:
                key = media_index.content_key(path)
                made = dataclasses.replace(house.films.named(name), id=tv_apps_library.file_id(key), key=key)
                house.films.films[made.id] = self.films[name] = made
        self.queue += [{"id": name.replace(".", "-"), "title": name, "duration": 600} for name in self.files]
        self.later = 0.0
        self.server.screens._clock = lambda: time.monotonic() + self.later
        self.apps = tv_apps_room.RoomApps(house.service, self.server)

    def dispatch(self, action, payload):
        if action == "media_path":
            key = payload.get("_portal_auth_key")
            if key is not None and not self.server.session_key_active(key):         # as the real room does
                raise portal.PortalRequestError(401, "Access removed")
            path = next(path for name, path in self.files.items() if name.replace(".", "-") == payload["id"])
            return {"path": str(path), "title": path.name, "duration": 600.0}
        return super().dispatch(action, payload)

    def rows(self):
        return self.server.screens.snapshot()

    def order(self, guest, row, action, **more):
        status, told, _ = self.request("POST", f"/api/screens/{row['id']}/command", {"action": action, **more},
                                       cookie=guest.cookie, csrf=guest.csrf)
        return status, told.get("error", "")


@pytest.fixture
def room(tmp_path):
    names = ("one.mp4", "two.mp4", "three.mp4", "song.mp3")
    house = tv_apps_client.House(tmp_path, dict.fromkeys(names, 600), folder=tmp_path)
    made = Room(tmp_path, house, shared=names, private=("upload.mp4",))
    made.queue.insert(1, made.queue.pop())                  # one, upload, two, three, song
    yield made
    made.apps.close()
    made.close()
    house.close()


@pytest.fixture
def tv(room):
    app = room.house.app(device="Den TV")
    app.link = app.connect()
    app.link.hear("ForceKeepAlive")
    app.call("POST", "/Sessions/Capabilities/Full", {"PlayableMediaTypes": ["Video"], "SupportsMediaControl": True,
                                                     "SupportedCommands": ["SetVolume"]})
    yield app
    app.link.close()


def begin(room, tv, guest, name, at=0, **more):
    """The guest's order, the app obeying it, and the row that results."""
    row = room.rows()[0]
    assert room.order(guest, row, "play", item=name.replace(".", "-"), start=at, **more) == (202, "")
    told = tv.link.hear("Play")["Data"]
    assert told["ItemIds"] == [room.films[name].id]
    assert told.get("StartPositionTicks", 0) == at * SECOND
    tv.play("start", room.films[name], at)
    return room.rows()[0]


def test_a_guest_starts_a_film_on_the_app_at_the_second_asked_for_and_steers_it(room, tv):
    guest = room.login("Bo")
    row = room.rows()[0]
    assert (row["name"], row["app"], row["ready"], row["state"]) == ("Den TV (Jellyfin app)", True, True, "idle")
    row = begin(room, tv, guest, "one.mp4", at=125)
    assert (row["state"], row["item"], row["title"]) == ("playing", "one-mp4", "one.mp4")
    assert 125 <= row["position"] < 130
    for action, command in (("pause", "Pause"), ("resume", "Unpause")):
        assert room.order(guest, row, action)[0] == 202
        assert tv.link.hear("Playstate")["Data"]["Command"] == command
        tv.play("progress", room.films["one.mp4"], 130, IsPaused=action == "pause", VolumeLevel=40)
        assert room.rows()[0]["state"] == ("paused" if action == "pause" else "playing")
    room.order(guest, row, "seek", value=300)
    assert tv.link.hear("Playstate")["Data"]["SeekPositionTicks"] == 300 * SECOND
    room.order(guest, row, "volume", value=30)
    assert tv.link.hear("GeneralCommand")["Data"]["Arguments"] == {"Volume": "30"}
    room.order(guest, row, "stop")
    assert tv.link.hear("Playstate")["Data"]["Command"] == "Stop"
    tv.play("stop", room.films["one.mp4"], 300)
    assert (room.rows()[0]["state"], room.rows()[0]["item"]) == ("idle", "")


@pytest.mark.parametrize("place", [None, -SECOND // 2])
def test_a_film_that_just_started_is_shown_at_its_beginning(room, tv, place):
    room.order(room.login("Bo"), room.rows()[0], "play", item="one-mp4")
    tv.link.hear("Play")
    tv.play("start", room.films["one.mp4"], None, PositionTicks=place)
    row = room.rows()[0]
    assert row["state"] == "playing" and row["position"] < 5


def test_the_end_of_a_film_starts_the_next_shared_one(room, tv):
    begin(room, tv, room.login("Bo"), "one.mp4", follow=True)
    tv.play("stop", room.films["one.mp4"], 599.4)
    assert tv.link.hear("Play")["Data"]["ItemIds"] == [room.films["two.mp4"].id]        # the upload was skipped
    tv.play("start", room.films["two.mp4"], 0)
    row = room.rows()[0]
    assert (row["item"], row["state"], row["follow"]) == ("two-mp4", "playing", True)
    tv.play("stop", room.films["two.mp4"], 599.9)
    assert tv.link.hear("Play")["Data"]["ItemIds"] == [room.films["three.mp4"].id]


WAITING = (["one-mp4", "upload-mp4", "two-mp4", "three-mp4", "song-mp3"], "", False, "idle")


def left(room):
    row = room.rows()[0]
    return [queued["id"] for queued in room.queue], row["item"], row["follow"], row["state"]


def test_a_film_stopped_on_the_tv_leaves_the_queue_waiting(room, tv):
    begin(room, tv, room.login("Bo"), "one.mp4", follow=True)
    tv.play("stop", room.films["one.mp4"], 580)
    assert left(room) == WAITING
    begin(room, tv, room.login("Cy"), "three.mp4")          # and nothing was sent before this


def test_another_film_chosen_on_the_tv_ends_the_rooms_hold(room, tv):
    begin(room, tv, room.login("Bo"), "one.mp4", follow=True)
    tv.play("start", room.films["two.mp4"], 0)              # without a word about the first
    row = room.rows()[0]
    assert (row["item"], row["title"], row["state"]) == ("", "", "playing")
    tv.play("stop", room.films["two.mp4"], 600)
    assert left(room) == WAITING
    begin(room, tv, room.login("Cy"), "three.mp4")          # and nothing was sent before this


def test_a_late_goodbye_from_the_earlier_film_changes_nothing(room, tv):
    guest = room.login("Bo")
    begin(room, tv, guest, "one.mp4", follow=True)
    row = room.rows()[0]
    room.order(guest, row, "play", item="one-mp4", start=10, follow=True)       # the same film, from elsewhere
    tv.link.hear("Play")
    tv.play("stop", room.films["one.mp4"], 600)
    assert (room.rows()[0]["state"], room.rows()[0]["item"]) == ("loading", "one-mp4")
    tv.play("start", room.films["one.mp4"], 10)
    assert room.rows()[0]["state"] == "playing"


def test_an_app_that_vanishes_near_the_end_leaves_the_queue_waiting(room, tv):
    guest = room.login("Bo")
    row = begin(room, tv, guest, "one.mp4", at=595, follow=True)
    tv.link.close()
    session = tv.session.id
    deadline = time.monotonic() + 10
    while room.house.service.sessions.controllable(room.house.service.sessions.get(session)):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    room.house.service.sessions.end(session)                # which reports the film as left there, 5 s from its end
    assert (room.rows()[0]["state"], room.rows()[0]["item"], len(room.queue)) == ("idle", "", 5)
    assert room.order(guest, row, "play", item="two-mp4") == (409, tv_apps_room.NOT_THERE)
    room.later = portal_screens.SCREEN_TTL + 1
    assert room.rows() == []


def test_a_refusal_says_what_to_do(room, tv):
    guest = room.login("Bo")
    row = room.rows()[0]
    status, why = room.order(guest, row, "play", item="upload-mp4")
    assert status == 415 and "not in a shared library folder" in why and "Share its folder in Settings" in why
    status, why = room.order(guest, row, "play", item="song-mp3")
    assert status == 415 and "does not play music" in why
    assert room.rows()[0]["state"] == "idle"
    begin(room, tv, guest, "one.mp4")
    tv.play("stop", room.films["one.mp4"], 0, Failed=True)
    assert (room.rows()[0]["state"], room.rows()[0]["error"]) == ("error", tv_apps_room.NOT_PLAYABLE)
    room.order(guest, row, "play", item="two-mp4")
    room.later = tv_apps_room.START_WITHIN + 1
    assert (room.rows()[0]["state"], room.rows()[0]["error"]) == ("error", tv_apps_room.NOT_STARTED)
    tv.play("start", room.films["two.mp4"], 0)              # slow, but there
    assert (room.rows()[0]["state"], room.rows()[0]["error"]) == ("playing", "")


def test_the_name_an_app_gives_itself_cannot_pose_as_the_main_tv(room):
    app = room.house.app(device="Living\u202e room\u200b TV\n" + "x" * 200)
    link = app.connect()
    link.hear("ForceKeepAlive")
    app.call("POST", "/Sessions/Capabilities/Full", {"PlayableMediaTypes": ["Video"], "SupportsMediaControl": True})
    name = room.rows()[0]["name"]
    assert name.startswith("Living room TV") and name.endswith(portal_screens.APP_MARK) and name.isprintable()
    assert len(name) <= portal_screens.MAX_NAME + len(portal_screens.APP_MARK)
    link.close()


def test_a_guest_needs_the_rooms_own_session_and_token(room, tv):
    path = f"/api/screens/{room.rows()[0]['id']}/command"
    guest = room.login("Bo")
    assert room.request("POST", path, {"action": "stop"})[0] == 401
    assert room.request("POST", path, {"action": "stop"}, cookie=guest.cookie)[0] == 403
