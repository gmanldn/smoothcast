"""Host magnet settings after the move to addons: DHT, the result limit and the owner's trackers."""
import json

import pytest

import find_extras
import magnet_sources as ms

T = "https://tracker.example.org/announce"


def policy_at(tmp_path):
    return ms.Policy(tmp_path / "magnet-discovery.json")


def test_defaults_are_dht_on_the_full_limit_and_the_bundled_trackers(tmp_path):
    assert policy_at(tmp_path).read() == {"dht": True, "webtorrent": True, "result_limit": ms.MAX_RESULTS,
                                          "trackers": list(ms.RECOMMENDED_TRACKERS)}
    assert set(ms.DEFAULT_POLICY) == {"dht", "webtorrent", "result_limit", "trackers"}   # one built-in source; addons are their own list


@pytest.mark.parametrize("bad", [
    None, [], {}, {"dht": True, "result_limit": 5}, {"dht": 1, "result_limit": 5, "trackers": []},
    {"dht": True, "result_limit": 0, "trackers": []}, {"dht": True, "result_limit": 51, "trackers": []},
    {"dht": True, "result_limit": True, "trackers": []}, {"dht": True, "result_limit": 5, "trackers": "x"},
    {"dht": True, "result_limit": 5, "trackers": ["https://127.0.0.1/announce"]},
    {"dht": True, "result_limit": 5, "trackers": [T + "?passkey=1"]},
    {"dht": True, "result_limit": 5, "trackers": [f"https://t{n}.example.org/announce" for n in range(101)]},
    {"dht": True, "result_limit": 5, "trackers": [], "webtorrent": 1},
    {"dht": True, "result_limit": 5, "trackers": [], "archive": True}])
def test_invalid_settings_are_refused_whole(bad):
    with pytest.raises(ValueError):
        ms.validate_policy(bad)


def test_trackers_are_canonical_deduplicated_and_dht_may_be_the_only_peer_source(tmp_path):
    policy = policy_at(tmp_path)
    saved = policy.save({"dht": True, "result_limit": 7, "trackers": [T, "HTTPS://Tracker.Example.org/announce"]})
    assert saved["trackers"] == [T] and policy.read() == saved
    assert policy.save({"dht": True, "result_limit": 7, "trackers": []})["trackers"] == []
    # With addons a stream names its own trackers, so neither DHT nor an owner tracker is required.
    assert policy.save({"dht": False, "result_limit": 7, "trackers": []})["dht"] is False


def test_a_file_saved_with_the_old_catalogue_switches_keeps_the_owners_other_choices(tmp_path):
    policy = policy_at(tmp_path)
    policy.store.write({"archive": False, "webtorrent": True, "archive_texts": True, "dht": False,
                        "result_limit": 12, "trackers": [T]})
    assert policy.read() == {"dht": False, "webtorrent": True, "result_limit": 12, "trackers": [T]}
    policy.store.write({"dht": "yes"})
    assert policy.read()["trackers"] == list(ms.RECOMMENDED_TRACKERS)   # unreadable: defaults


def test_worker_options_carry_the_owners_trackers_then_the_addons(tmp_path):
    policy = {"dht": True, "result_limit": 5, "trackers": [T]}
    addon = "udp://addon.example.org:1337/announce"
    assert ms.tracker_list(policy, [addon, T, "junk"]) == [T, addon]
    assert ms.tracker_options(policy, [addon]) == [
        "--enable-dht=true", f"--bt-tracker={T},{addon}", "--bt-tracker-connect-timeout=10", "--bt-tracker-timeout=15"]
    assert ms.tracker_options({"dht": False, "result_limit": 5, "trackers": []}) == ["--enable-dht=false"]


def test_saving_validates_everything_before_anything_is_written(tmp_path):
    policy, features = policy_at(tmp_path), find_extras.Features(tmp_path / "find-extras.json")
    body = {"dht": True, "result_limit": 9, "trackers": [T], "test_trackers": True,
            "find_features": {"seasons": False}}
    assert ms.save_settings(body, policy=policy, features=features) == {"dht": True, "webtorrent": True, "result_limit": 9, "trackers": [T]}
    assert features.read()["seasons"] is False and "test_trackers" not in json.loads(policy.store.path.read_text())
    for bad in ({**body, "result_limit": 99}, {**body, "find_features": {"nope": True}}, {**body, "test_trackers": "yes"},
                {**body, "search_links": []}, {**body, "use_harvested_trackers": True}, None):
        with pytest.raises(ValueError):
            ms.save_settings(bad, policy=policy, features=features)
    assert policy.read()["result_limit"] == 9


def test_a_refused_list_switch_write_restores_the_previous_policy(tmp_path):
    policy = policy_at(tmp_path)
    policy.save({"dht": True, "result_limit": 9, "trackers": [T]})

    class Refusing:
        def save(self, value):
            return False

    with pytest.raises(OSError):
        ms.save_settings({"dht": False, "result_limit": 3, "trackers": [], "find_features": {"seasons": True}},
                         policy=policy, features=Refusing())
    assert policy.read() == {"dht": True, "webtorrent": True, "result_limit": 9, "trackers": [T]}


def test_the_host_view_has_addons_and_the_guest_view_has_neither_addons_nor_trackers(tmp_path, monkeypatch):
    monkeypatch.setattr(ms.paths, "state_dir", lambda: tmp_path)
    host, guest = ms.settings_snapshot(), ms.shared_snapshot()
    assert set(host) == {"policy", "addons", "indexers", "find_features", "find_daily", "defaults", "tracker_limit",
                         "owner_trackers", "tracker_testing", "tracker_test_since"}
    assert [a["name"] for a in host["addons"]["addons"]] == ["Cinemeta"]
    assert set(guest) == {"find_features", "find_daily"} and "health" not in guest["find_features"]
    assert set(guest["find_daily"]) == {"releases"}


def test_the_bundled_default_trackers_are_valid_distinct_and_fit_the_owner_limit():
    bundled = list(ms.RECOMMENDED_TRACKERS)
    assert 1 <= len(bundled) <= ms.MAX_TRACKERS and len(set(bundled)) == len(bundled)
    assert [ms.tracker_book.canonical(url) for url in bundled] == bundled
    assert ms.validate_policy({**ms.DEFAULT_POLICY})["trackers"] == bundled   # a new install starts with all of them
    assert {url.split(":", 1)[0] for url in bundled} == {"http", "https", "udp"}


def test_open_films_stay_off_for_old_files_and_old_pages(tmp_path):
    policy = policy_at(tmp_path)
    policy.store.write({"dht": True, "result_limit": 9, "trackers": [T]})
    assert policy.read()["webtorrent"] is True   # saved before the switch existed
    policy.store.write({"webtorrent": False, "archive": True, "dht": True, "result_limit": 9, "trackers": [T]})
    assert policy.read()["webtorrent"] is False   # an owner who had switched this source off keeps that choice
    page_without_the_switch = {"dht": False, "result_limit": 9, "trackers": [T]}
    assert ms.save_settings(page_without_the_switch, policy=policy)["webtorrent"] is False
    assert ms.save_settings({**page_without_the_switch, "webtorrent": True}, policy=policy)["webtorrent"] is True


# SmoothCast 2.8 refuses a policy that does not hold exactly these keys, and then uses its own
# defaults: DHT and every search source on, and the owner's trackers gone.
_KEYS_2_8 = {"archive", "webtorrent", "dht", "result_limit", "trackers"}


@pytest.mark.parametrize("stored, kept", [({"archive": False}, False), ({"archive": True}, True),
                                          ({}, True), ({"archive": "no"}, True)])
def test_saved_policy_still_opens_in_2_8(tmp_path, stored, kept):
    policy = ms.Policy(tmp_path / "magnet-discovery.json")
    mine = {"webtorrent": False, "dht": False, "result_limit": 5,
            "trackers": ["udp://tracker.example.org:1337/announce"]}
    assert policy.store.write({**mine, **stored})
    assert policy.save({**mine, "result_limit": 4}) == {**mine, "result_limit": 4}
    raw = policy.store.read()
    assert {key for key in raw if not key.startswith("_")} == _KEYS_2_8
    assert raw["archive"] is kept
    assert policy.read() == {**mine, "result_limit": 4}


def test_a_failed_switch_save_restores_a_policy_2_8_can_open(tmp_path):
    policy = ms.Policy(tmp_path / "magnet-discovery.json")
    mine = {"webtorrent": False, "dht": False, "result_limit": 5,
            "trackers": ["udp://tracker.example.org:1337/announce"]}
    assert policy.store.write({**mine, "archive": False})

    class Broken:
        def save(self, _switches):
            return False

    switches = find_extras.Features(tmp_path / "find.json").read()
    with pytest.raises(OSError, match="list search"):
        ms.save_settings({**mine, "result_limit": 7, "find_features": switches},
                                     policy=policy, features=Broken())
    raw = policy.store.read()
    assert raw["archive"] is False and raw["result_limit"] == 5
