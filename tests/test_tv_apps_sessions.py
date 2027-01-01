"""TV apps: what each app plays, where people stopped, and what other apps are told."""
import sqlite3
import types

import pytest
import tv_apps_client

import tv_apps_progress
import tv_apps_sessions
from tv_apps_store import Store

FULL = {"PlayableMediaTypes": ["Audio", "Video"], "SupportedCommands": ["DisplayMessage", "SetVolume"],
        "SupportsMediaControl": True, "DeviceProfile": {"Name": "x"}}


@pytest.fixture
def house(tmp_path):
    made = tv_apps_client.House(tmp_path, {"Film": 600, "Short": 60, "Unknown": 0})
    yield made
    made.close()


def row(app, of=None):
    status, rows = app.call("GET", "/Sessions")
    assert status == 200
    return next(r for r in rows if r["Id"] == (of or app).id)


# The figures below were read off the reference server, one report at a time.
@pytest.mark.parametrize(("name", "at", "position", "played"), [
    ("Film", 12, 0, False), ("Film", 29.4, 0, False), ("Film", 30.6, 30.6, False), ("Film", 300, 300, False),
    ("Film", 539.4, 539.4, False), ("Film", 540.6, 0, True), ("Film", 9999, 0, True),
    ("Short", 1.2, 0, False), ("Short", 3.1, 0, True), ("Short", 30, 0, True), ("Unknown", 40, 40, False)])
def test_where_a_film_was_stopped_follows_the_reference_server(house, name, at, position, played):
    app, item = house.app(), house.films.named(name)
    app.play("start", item, 0)
    app.play("stop", item, at)
    assert (app.saved(item).position, app.saved(item).played, app.saved(item).count) == (position, played, 1)


def test_starting_again_keeps_the_place_and_a_watched_film_stays_watched(house):
    app, film = house.app(), house.films.named("Film")
    app.play("start", film, 0)
    app.play("stop", film, 300)
    app.play("start", film, 0)
    assert (app.saved(film).position, app.saved(film).count) == (300, 2)
    app.play("stop", film, 599)
    app.play("start", film, 0)
    app.play("stop", film, 200)
    assert (app.saved(film).position, app.saved(film).played) == (200, True)


def test_a_failed_stop_changes_nothing_and_one_without_a_place_counts_as_watched(house):
    app, film = house.app(), house.films.named("Film")
    app.play("start", film, 0)
    app.play("stop", film, 300)
    app.play("start", film, 0)
    app.play("stop", film, 599, Failed=True)
    assert (app.saved(film).position, app.saved(film).played) == (300, False)
    app.play("stop", film, None)
    assert (app.saved(film).position, app.saved(film).played, app.saved(film).count) == (0, True, 3)


@pytest.mark.parametrize("place", [True, -5, "12", 1 << 60, [1], None])
def test_a_nonsense_place_never_overwrites_a_real_one(house, place):
    app, film = house.app(), house.films.named("Film")
    app.play("start", film, 0)
    app.play("stop", film, 300)
    app.play("progress", film, None, PositionTicks=place, IsPaused=True)
    assert app.saved(film).position == 300
    app.call("POST", "/Sessions/Playing/Progress", {"ItemId": "0" * 32, "PositionTicks": 1})


@pytest.mark.parametrize("place", [None, -5_000_000])
def test_a_film_that_starts_without_a_place_starts_at_the_beginning(house, place):
    app, film = house.app(), house.films.named("Film")

    def shown():
        return app.call("GET", "/Sessions")[1][0]["PlayState"]["PositionTicks"]
    app.play("start", film, None, PositionTicks=place, IsPaused=True)
    assert shown() == 0
    app.play("progress", film, 100, IsPaused=True)
    app.play("start", film, None, PositionTicks=place, IsPaused=True)       # the same film, from the top
    assert shown() == 0


def test_a_stop_before_the_beginning_is_not_a_film_watched(house):
    app, film = house.app(), house.films.named("Film")
    app.play("start", film, None)
    app.play("stop", film, None, PositionTicks=-5_000_000)
    assert (app.saved(film).played, app.saved(film).position) == (False, 0)


def test_many_reports_a_second_are_few_writes_and_a_power_cut_loses_seconds(tmp_path):
    clock, store = [100.0], Store(tmp_path / "db")
    writes = []
    update = store.update_play
    store.update_play = lambda *a, **k: (writes.append(k), update(*a, **k))[1]
    places = tv_apps_progress.Places(store, clock=lambda: clock[0])
    places.started("ana", "film")
    worst = 0.0
    for step in range(1200):                                # two minutes, ten reports a second
        clock[0] = 100 + step / 10
        places.moved("ana", "film", {"position": step / 10})
        places.flush()
        worst = max(worst, step / 10 - store.play("ana", "film").position)
    assert len(writes) <= 14 and worst <= 15
    places.moved("ana", "film", {"position": 119.9}, at_once=True)
    assert store.play("ana", "film").position == 119.9
    store.close()


def test_a_place_that_could_not_be_saved_is_tried_again(tmp_path):
    store, clock = Store(tmp_path / "db"), [100.0]
    places = tv_apps_progress.Places(store, clock=lambda: clock[0])
    places.started("ana", "film")
    clock[0] = 101
    places.moved("ana", "film", {"position": 50})
    update = store.update_play

    def busy(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")
    store.update_play = busy
    with pytest.raises(sqlite3.OperationalError):
        places.flush(everything=True)
    store.update_play = update
    places.flush(everything=True)
    assert store.play("ana", "film").position == 50
    store.close()


def test_every_app_sees_what_the_others_play(house):
    tv, phone, film = house.app(device="den"), house.app("Ben", "phone"), house.films.named("Film")
    assert tv.call("POST", "/Sessions/Capabilities/Full", FULL)[0] == 204
    link = tv.connect()
    link.hear("ForceKeepAlive")
    tv.play("start", film, 0)
    tv.play("progress", film, 100, IsPaused=True, VolumeLevel=40, SubtitleStreamIndex=2,
            NowPlayingQueue=[{"Id": film.id, "PlaylistItemId": "p1"}])
    seen = row(phone, tv)
    assert (seen["UserName"], seen["DeviceName"], seen["SupportsRemoteControl"]) == ("Ana", "den", True)
    assert seen["NowPlayingItem"]["Id"] == film.id and seen["NowPlayingQueue"] == [{"Id": film.id, "PlaylistItemId": "p1"}]
    state = seen["PlayState"]
    assert (state["PositionTicks"], state["IsPaused"], state["VolumeLevel"]) == (1_000_000_000, True, 40)
    assert "DeviceProfile" not in seen["Capabilities"] and "LastPausedDate" in seen
    tv.play("stop", film, 100)
    assert "NowPlayingItem" not in row(phone, tv)
    link.close()


def test_the_list_can_be_narrowed_and_an_app_that_left_is_gone(house):
    tv, phone = house.app(device="den"), house.app(device="phone")
    tv.call("POST", "/Sessions/Capabilities?playableMediaTypes=Video,Audio&supportsMediaControl=true")
    link = tv.connect()
    link.hear("ForceKeepAlive")

    def ids(query):
        return [r["Id"] for r in phone.call("GET", "/Sessions" + query)[1]]
    assert set(ids("")) == {tv.id, phone.id}
    assert ids("?deviceId=den") == [tv.id]
    assert ids(f"?controllableByUserId={phone.session.user.id}") == [tv.id]
    link.put(link.frame(8))
    assert link.read()[0] == 8 and link.read() is None
    house.service.sessions.close_all()
    assert ids("") == [phone.id]
    again = tv.connect()                                    # still known to be controllable
    again.hear("ForceKeepAlive")
    assert ids(f"?controllableByUserId={phone.session.user.id}") == [tv.id]
    again.close()


def test_a_large_change_reads_the_history_once_and_comes_in_several_messages(tmp_path, monkeypatch):
    house = tv_apps_client.House(tmp_path, {f"Film {n}": 600 for n in range(1200)})
    try:
        app = house.app()
        link = app.connect()
        link.hear("ForceKeepAlive")
        read, reads = house.service.store.plays, []
        monkeypatch.setattr(house.service.store, "plays", lambda uid: reads.append(uid) or read(uid))
        house.service.sessions.user_data_changed(app.session.user.id, [item.id for item in house.films.items()])
        assert reads == [app.session.user.id]
        parts = [link.hear("UserDataChanged")["Data"]["UserDataList"] for _ in range(3)]
        assert [len(part) for part in parts] == [500, 500, 201]             # and the view they are in, once
        assert len({row["ItemId"] for part in parts for row in part}) == 1201
        link.close()
    finally:
        house.close()


def test_the_same_persons_apps_hear_about_a_change_and_others_do_not(house):
    tv, phone, other = house.app(device="den"), house.app(device="phone"), house.app("Ben", "tablet")
    links = [app.connect() for app in (tv, phone, other)]
    for link in links:
        link.hear("ForceKeepAlive")
    film = house.films.named("Film")
    tv.play("start", film, 0)
    tv.play("stop", film, 300)
    for link in links[:2]:
        link.hear("UserDataChanged")
        told = link.hear("UserDataChanged")["Data"]
        assert told["UserId"] == tv.session.user.id
        assert [r["ItemId"] for r in told["UserDataList"]] == [film.id, house.films.view.id]
        assert told["UserDataList"][0]["PlaybackPositionTicks"] == 3_000_000_000
    house.service.sessions.library_changed(added=["a" * 32])
    got = links[2].read()
    assert b"LibraryChanged" in got[1] and b"UserData" not in got[1]
    for link in links:
        link.close()


def test_an_app_can_watch_the_session_list_until_it_asks_to_stop(house):
    app = house.app()
    link = app.connect()
    link.say("SessionsStart", "0,1000")
    assert link.hear("Sessions")["Data"][0]["Id"] == app.id
    link.hear("Sessions")
    link.say("SessionsStop")
    link.say("KeepAlive")
    link.hear("KeepAlive")
    sessions = house.service.sessions
    assert not sessions._watching
    link.put(link.frame(1, b"not json"))
    while (got := link.read())[0] != 8:
        pass
    assert got[1] == b"\x03\xef"
    link.close()


def test_signing_out_ends_that_apps_connection_and_signing_everyone_out_ends_all(house):
    tv, phone = house.app(device="den"), house.app(device="phone")
    links = [tv.connect(), phone.connect()]
    for link in links:
        link.hear("ForceKeepAlive")
    assert tv.call("POST", "/Sessions/Logout")[0] == 204
    assert links[0].read()[0] == 8 and tv.call("GET", "/Sessions")[0] == 401
    house.service.auth.revoke_all()
    assert links[1].read()[0] == 8 and phone.call("GET", "/Sessions")[0] == 401


def make(tmp_path, clock, ended):
    films = tv_apps_client.Films({"Film": 600})
    service = types.SimpleNamespace(store=Store(tmp_path / "db"), library=films, server_id="s",
                                    playback=types.SimpleNamespace(stopped=ended.append))
    service.sessions = tv_apps_sessions.Sessions(service, clock=lambda: clock[0])
    service.sessions._keep_ticking = lambda: None           # the test turns the clock itself
    return service, films.named("Film")


def test_a_film_moves_on_between_reports_but_a_vanished_app_is_let_go_with_its_place(tmp_path):
    clock, ended = [1000.0], []
    service, film = make(tmp_path, clock, ended)
    user = service.store.ensure_user("Ana")
    session = tv_apps_sessions.Session("s1", user, "den", "Den", "Test", "1", "127.0.0.1")
    sessions, heard = service.sessions, []
    sessions.on_report.append(lambda _id, kind, playing: heard.append((kind, playing.position)))

    def told(kind, at):
        sessions.report(session, kind, {"ItemId": film.id, "PositionTicks": at * 10_000_000, "PlaySessionId": "p1"})

    told("start", 0)
    told("progress", 100)
    clock[0] += 7
    assert sessions.position(sessions.get("s1").playing) == 107
    clock[0] += 200
    assert sessions.position(sessions.get("s1").playing) == 130     # a guess, so never far
    sessions.tick()
    assert service.store.play(user.id, "Film").position == 100
    clock[0] += 200
    sessions.tick()
    assert sessions.get("s1").playing is None and heard[-1] == ("stop", 100)
    assert ended == ["p1"]                                  # and its conversion, if any, is freed
    told("start", 0)
    told("stop", 50)
    told("start", 0)
    sessions.end("s1")
    assert ended == ["p1"] * 3
    sessions.note(session)
    clock[0] += 2000
    sessions.tick()
    assert sessions.get("s1") is None
    service.store.close()


def test_a_film_that_is_replaced_without_a_word_has_ended(tmp_path):
    clock, ended, heard = [1000.0], [], []
    service, film = make(tmp_path, clock, ended)
    other = tv_apps_client.Films({"Other": 600}).named("Other")
    service.library.films[other.id] = other
    session = tv_apps_sessions.Session("s1", service.store.ensure_user("Ana"), "den", "Den", "Test", "1", "127.0.0.1")
    service.sessions.on_report.append(lambda _id, kind, playing: heard.append((kind, playing.item.name)))
    for item in (film, other):                              # what the mpv app does when told to play something else
        service.sessions.report(session, "start", {"ItemId": item.id, "PositionTicks": 0, "PlaySessionId": item.name})
    assert heard == [("start", "Film"), ("stop", "Film"), ("start", "Other")] and ended == ["Film"]
    service.store.close()
