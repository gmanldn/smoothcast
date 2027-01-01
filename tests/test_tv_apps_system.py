"""TV apps: what an app asks before it shows anything, over the real listener."""
import json

import pytest
from tv_apps_shelf import PIN, Shelf


@pytest.fixture
def house(tmp_path):
    made = Shelf(tmp_path)
    yield made
    made.close()


def test_an_app_finds_the_room_before_signing_in(house):
    info = house.get("/System/Info/Public")
    assert (info["ServerName"], info["ProductName"], info["Version"]) == ("Den", "Jellyfin Server", "12.4.0")
    assert info["Id"] == house.service.server_id and info["StartupWizardCompleted"] is True
    assert info["LocalAddress"] == f"http://127.0.0.1:{house.service.port}"
    assert house.get("/System/Ping") == house.json("POST", "/System/Ping") == "Jellyfin Server"
    assert "House PIN" in house.get("/Branding/Configuration")["LoginDisclaimer"]
    assert house.call("GET", "/System/Info")[0] == 401


@pytest.mark.parametrize("body", [
    {"Username": "Ana", "Pw": PIN},
    {"username": "Ana", "Pw": PIN},                      # Jellyfin MPV Shim 3.3.0
    {"Username": "Ana", "Password": PIN},
])
def test_a_name_and_the_house_pin_sign_in(house, body):
    told = house.json("POST", "/Users/AuthenticateByName", body)
    assert told["User"]["Name"] == "Ana" and told["ServerId"] == house.service.server_id
    assert told["SessionInfo"]["DeviceName"] == "Den TV" and told["SessionInfo"]["UserId"] == told["User"]["Id"]
    house.token, house.user = told["AccessToken"], told["User"]["Id"]
    assert house.get("/Users/Me") == house.get("/Users/{u}") == house.get("/Users")[0]


def test_nobody_is_an_administrator_and_a_wrong_pin_is_refused(house):
    assert house.call("POST", "/Users/AuthenticateByName", {"Username": "Ana", "Pw": "1"})[0] == 401
    policy = house.sign_in()["User"]["Policy"]
    for power in ("IsAdministrator", "EnableContentDeletion", "EnableLiveTvAccess", "EnableLiveTvManagement",
                  "EnableRemoteControlOfOtherUsers", "EnableCollectionManagement"):
        assert policy[power] is False
    assert policy["SyncPlayAccess"] == "None" and policy["EnableMediaPlayback"] is True


def test_names_are_listed_only_in_a_house_without_a_pin(house, tmp_path):
    house.sign_in()
    assert json.loads(house.call("GET", "/Users/Public", token="")[2]) == []
    open_house = Shelf(tmp_path / "open", pin=False)
    try:
        assert "LoginDisclaimer" not in open_house.get("/Branding/Configuration")
        told = open_house.json("POST", "/Users/AuthenticateByName", {"Username": "Ben", "Pw": ""})
        assert told["User"]["HasPassword"] is False
        assert [u["Name"] for u in json.loads(open_house.call("GET", "/Users/Public", token="")[2])] == ["Ben"]
    finally:
        open_house.close()


def test_one_person_cannot_ask_as_another(house):
    ana = house.sign_in("Ana")["User"]["Id"]
    house.sign_in("Ben")
    for path in (f"/Users/{ana}", f"/UserViews?userId={ana}", f"/Users/{ana}/Items", f"/Items?userId={ana}",
                 f"/DisplayPreferences/home?client=x&userId={ana}"):
        assert house.call("GET", path)[0] == 403, path
    assert house.call("POST", f"/Users/Configuration?userId={ana}", {})[0] == 403


def test_choices_made_in_an_app_are_kept_for_that_person(house):
    house.sign_in("Ana")
    house.json("POST", "/Users/Configuration", {
        "AudioLanguagePreference": "fra", "SubtitleMode": "Always", "HidePlayedInLatest": "yes", "Other": 1},
        expect=204)
    kept = house.get("/Users/Me")["Configuration"]
    assert (kept["AudioLanguagePreference"], kept["SubtitleMode"], kept["HidePlayedInLatest"]) == ("fra", "Always", True)
    assert "Other" not in kept
    house.sign_in("Ben")
    assert house.get("/Users/Me")["Configuration"]["SubtitleMode"] == "Default"


def test_screen_layouts_are_kept_per_app_and_do_not_grow_without_end(house):
    house.sign_in()
    fresh = house.get("/DisplayPreferences/usersettings?client=emby")
    assert fresh["CustomPrefs"]["skipForwardLength"] == "30000" and fresh["SortBy"] == "SortName"
    fresh["CustomPrefs"]["homesection0"], fresh["SortBy"] = "resume", "DateCreated"
    house.json("POST", "/DisplayPreferences/usersettings?client=emby", fresh, expect=204)
    kept = house.get("/DisplayPreferences/usersettings?client=emby")
    assert kept == fresh
    assert house.get("/DisplayPreferences/usersettings?client=roku")["SortBy"] == "SortName"
    for number in range(45):
        house.json("POST", f"/DisplayPreferences/view{number}?client=emby", {"SortBy": "Name"}, expect=204)
    assert house.get("/DisplayPreferences/usersettings?client=emby")["SortBy"] == "SortName"
    assert house.get("/DisplayPreferences/view44?client=emby")["SortBy"] == "Name"


def test_the_speed_test_sends_what_was_asked_up_to_a_limit(house):
    house.sign_in()
    status, _, data = house.call("GET", "/Playback/BitrateTest?size=500000")
    assert (status, len(data)) == (200, 500000) and len(set(data[:4096])) > 200
    assert len(house.call("GET", "/Playback/BitrateTest?size=100000000")[2]) == 16 * 1024 * 1024
    assert house.call("GET", "/Playback/BitrateTest?size=0")[0] == 400


def test_what_the_room_does_not_have_answers_empty(house):
    house.sign_in()
    for path in ("/LiveTv/Channels", "/LiveTv/Programs/Recommended", "/Channels", "/LiveTv/Recordings"):
        assert house.get(path) == {"Items": [], "TotalRecordCount": 0, "StartIndex": 0}
    for path in ("/SyncPlay/List", "/Plugins", "/Packages", "/ScheduledTasks", "/web/ConfigurationPages"):
        assert house.get(path) == []
    assert house.get("/LiveTv/Info")["IsEnabled"] is False
    english = next(c for c in house.get("/Localization/Cultures") if c["Name"] == "English")
    assert (english["TwoLetterISOLanguageName"], english["ThreeLetterISOLanguageName"]) == ("en", "eng")
