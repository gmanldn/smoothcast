"""TV apps: one app controlling another. Every expected message was recorded from the reference server."""
import json

import pytest
import tv_apps_client

import plex_library_import
import tv_apps_library

NOBODY = "0" * 32


@pytest.fixture
def house(tmp_path):
    made = tv_apps_client.House(tmp_path, {"Film": 600, "Other": 600})
    made.films.add_series("Show", ["one", "two"], ["three"])
    yield made
    made.close()


@pytest.fixture
def pair(house):
    """A TV with its connection open, and somebody else's phone."""
    tv, phone = house.app(device="den"), house.app("Ben", "phone")
    link = tv.connect()
    link.hear("ForceKeepAlive")
    yield tv, phone, link
    link.close()


def ids(house, *names):
    return [house.films.named(name).id for name in names]


def test_play_reaches_the_app_in_the_reference_servers_words(house, pair):
    tv, phone, link = pair
    film, other = ids(house, "Film", "Other")
    ask = f"/Sessions/{tv.id}/Playing"
    assert phone.call("POST", f"{ask}?playCommand=PlayNow&itemIds={film},{other}&startPositionTicks=300000000")[0] == 204
    told = link.hear("Play")
    assert list(told) == ["MessageId", "Data", "MessageType"]
    assert told["Data"] == {"ItemIds": [film, other], "StartPositionTicks": 300000000, "PlayCommand": "PlayNow",
                            "ControllingUserId": phone.session.user.id}
    phone.call("POST", f"{ask}?playCommand=playnext&itemIds={film}&startIndex=0&audioStreamIndex=1"
                       f"&subtitleStreamIndex=2&mediaSourceId={film}")
    assert link.hear("Play")["Data"] == {
        "ItemIds": [film], "PlayCommand": "PlayNext", "ControllingUserId": phone.session.user.id,
        "SubtitleStreamIndex": 2, "AudioStreamIndex": 1, "MediaSourceId": film, "StartIndex": 0}
    phone.call("POST", f"{ask}?playCommand=PlayShuffle&itemIds={film}&itemIds={other}")
    told = link.hear("Play")["Data"]
    assert (sorted(told["ItemIds"]), told["PlayCommand"]) == (sorted([film, other]), "PlayNow")


def test_one_episode_means_from_here_on(house, pair):
    tv, phone, link = pair
    phone.call("POST", f"/Sessions/{tv.id}/Playing?playCommand=PlayNow&itemIds={ids(house, 'two')[0]}")
    assert link.hear("Play")["Data"]["ItemIds"] == ids(house, "two", "three")


def keep(house, kind, name, owner, *names):
    """Write a list the way a move from Plex does."""
    ident = tv_apps_library.item_id(kind, owner + name)
    with house.service.store.transaction() as db:
        for statement in plex_library_import.SCHEMA:
            db.execute(statement)
        db.execute("INSERT INTO lists VALUES (?,?,?,?,?,'')", (ident, owner, kind, name, json.dumps(ids(house, *names))))
    return ident


def test_a_list_arrives_as_the_files_in_it(house, pair):
    """The TV is signed in as somebody else, who cannot open this person's playlist. This is the room's own
    rule, not a recorded answer."""
    tv, phone, link = pair
    ben, ana = phone.session.user.id, tv.session.user.id
    order = ("Other", "two", "Film", "Other")

    def send(*wanted):
        return phone.call("POST", f"/Sessions/{tv.id}/Playing?playCommand=PlayNow&itemIds={','.join(wanted)}")[0]
    mine, one = keep(house, "Playlist", "Mine", ben, *order), keep(house, "Playlist", "One", ben, "two")
    for ident, names in ((mine, order), (one, ("two",)), (keep(house, "BoxSet", "Best", "", "Show"), ("one", "two", "three"))):
        assert send(ident) == 204
        assert link.hear("Play")["Data"]["ItemIds"] == ids(house, *names)
    hers = keep(house, "Playlist", "Hers", ana, "Film")
    assert send(hers) == send("f" * 32) == send(mine, hers) == 400          # the same for hers as for none
    assert send(keep(house, "Playlist", "Empty", ben)) == 400


def test_pause_seek_and_commands_reach_the_app(house, pair):
    tv, phone, link = pair
    ben, base = phone.session.user.id, f"/Sessions/{tv.id}"
    phone.call("POST", f"{base}/Playing/pause")
    assert link.hear("Playstate")["Data"] == {"Command": "Pause", "ControllingUserId": ben}
    phone.call("POST", f"{base}/Playing/Seek?seekPositionTicks=600000000")
    assert link.hear("Playstate")["Data"] == {"Command": "Seek", "SeekPositionTicks": 600000000, "ControllingUserId": ben}
    for path, body, name, arguments, sender in (
            ("/Command", {"Name": "SetVolume", "Arguments": {"Volume": "40"}}, "SetVolume", {"Volume": "40"}, ben),
            ("/Command/Mute", None, "Mute", {}, ben), ("/System/GoHome", None, "GoHome", {}, ben),
            ("/Message", {"Header": "Hi", "Text": "There", "TimeoutMs": 4000}, "DisplayMessage",
             {"Header": "Hi", "Text": "There", "TimeoutMs": "4000"}, NOBODY),
            ("/Message", {"Text": "There"}, "DisplayMessage", {"Header": "Message from Server", "Text": "There"}, NOBODY),
            (f"/Viewing?itemType=Movie&itemId={ids(house, 'Film')[0]}&itemName=Abc", None, "DisplayContent",
             {"ItemId": ids(house, "Film")[0], "ItemName": "Abc", "ItemType": "Movie"}, NOBODY)):
        assert phone.call("POST", base + path, body)[0] == 204
        assert link.hear("GeneralCommand")["Data"] == {"Name": name, "ControllingUserId": sender, "Arguments": arguments}


def test_what_cannot_be_done_is_refused_like_the_reference_server(house, pair):
    tv, phone, _ = pair
    film, base = ids(house, "Film")[0], f"/Sessions/{tv.id}"
    for path, body, status in (
            (f"{base}/Playing?playCommand=PlayNow&itemIds={'0' * 32}", None, 400),
            (f"{base}/Playing?playCommand=Bogus&itemIds={film}", None, 400), (f"{base}/Playing/Bogus", None, 400),
            (f"{base}/Playing/Seek", None, 400), (f"{base}/Command", {"Name": "Bogus"}, 400),
            (f"{base}/Command", {"Name": "SetVolume"}, 400), (f"{base}/Message", {"Header": "x"}, 400),
            (f"/Sessions/{NOBODY}/Playing/Pause", None, 404), (f"/Sessions/{phone.id}/Playing/Pause", None, 204)):
        phone.call("GET", "/Sessions")
        assert phone.call("POST", path, body)[0] == status, path


def test_the_rooms_volume_limit_holds_for_apps_too(house, pair):
    tv, phone, link = pair
    ask = f"/Sessions/{tv.id}/Command"

    def volume(level):
        return phone.call("POST", ask, {"Name": "SetVolume", "Arguments": {"Volume": level}})[0]
    assert volume(95) == 204
    assert link.hear("GeneralCommand")["Data"]["Arguments"] == {"Volume": "60"}
    tv.play("start", house.films.named("Film"), 0, VolumeLevel=80)
    assert volume(90) == 403 and phone.call("POST", ask + "/VolumeUp")[0] == 403
    assert volume(70) == 204
    assert link.hear("GeneralCommand")["Data"]["Arguments"] == {"Volume": "70"}
