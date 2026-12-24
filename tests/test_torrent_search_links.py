"""Owner torrent search links and the tickable tracker catalogue (#9139). No network."""
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import api_spec
import find_extras
import magnet_sources
import tracker_book
from store import Store


def _link(**change):
    return {"name": "Mine", "url": "https://example.org/s?q={query}", "on": True, "guests": False, **change}


def _stores(tmp_path):
    return dict(policy=magnet_sources.Policy(tmp_path / "policy.json"),
                book=tracker_book.Book(tmp_path / "book.json"),
                links=magnet_sources.SearchLinks(tmp_path / "links.json"))


def test_prefill_is_full_ticked_and_valid(tmp_path):
    rows = magnet_sources.SearchLinks(tmp_path / "links.json").read()
    assert len(rows) == 8 and all(row["on"] for row in rows)
    assert magnet_sources.validate_search_links(rows) == rows
    hosts = {urlsplit(row["url"]).hostname for row in rows}
    assert hosts == {"www.archive.org", "academictorrents.com", "linuxtracker.org", "fosstorrents.com"}


@pytest.mark.parametrize("url", [
    "ftp://example.org/{query}", "javascript:alert('{query}')", "https://example.org/search",
    "https://user:pass@example.org/{query}", "https://{query}/", "https://{query}.example.org/",
    "https://example.org/{query}{other}", "https://example.org/a b{query}", "https:///{query}",
    "https://example.org:bad/{query}", "https://example.org\\@evil.org/{query}",
    "https://example.org/" + "a" * 512 + "{query}", "//example.org/{query}", 5,
])
def test_unsafe_link_templates_are_refused(url):
    with pytest.raises(ValueError):
        magnet_sources.validate_search_links([_link(url=url)])


def test_link_list_shape_and_bounds():
    for bad in (None, [_link(on=1)], [_link(name="")], [_link(name="x" * 61)], [_link(name="a\nb")],
                [{"name": "n", "url": "https://example.org/{query}"}], [_link(guests=1)], [_link(extra=True)],
                [_link(url=f"https://example.org/{i}?q={{query}}") for i in range(25)]):
        with pytest.raises(ValueError):
            magnet_sources.validate_search_links(bad)


def test_saved_links_persist_removed_prefill_stays_removed_and_policy_is_untouched(tmp_path):
    stores = _stores(tmp_path)
    owner = {**magnet_sources.DEFAULT_POLICY, "trackers": ["udp://tracker.example.org:6969/announce"]}
    magnet_sources.save_settings({**owner, "search_links": [_link()]}, **stores)
    assert magnet_sources.SearchLinks(tmp_path / "links.json").read() == [_link()]
    assert magnet_sources.Policy(tmp_path / "policy.json").read() == owner
    magnet_sources.save_settings(dict(owner), **stores)  # an older page sends no links
    assert stores["links"].read() == [_link()]
    magnet_sources.save_settings({**owner, "search_links": []}, **stores)
    assert stores["links"].read() == []


def test_bad_or_unsaved_links_leave_the_policy_as_it_was(tmp_path):
    stores = _stores(tmp_path)
    before = stores["policy"].read()
    changed = {**before, "result_limit": 3}
    with pytest.raises(ValueError):
        magnet_sources.save_settings({**changed, "search_links": [_link(url="ftp://x/{query}")]}, **stores)
    assert stores["policy"].read() == before
    stores["links"] = SimpleNamespace(save=lambda _value: False)
    with pytest.raises(OSError):
        magnet_sources.save_settings({**changed, "search_links": [_link()]}, **stores)
    assert stores["policy"].read() == before


def test_catalogue_keeps_owner_trackers_first_and_adds_every_bundled_one():
    mine = "udp://mine.example.org:80/announce"
    rows = magnet_sources.tracker_catalogue([mine], ["not a tracker", mine])
    assert rows[0] == mine and len(rows) == len(set(rows))
    assert set(magnet_sources.RECOMMENDED_TRACKERS) | set(tracker_book.BOOTSTRAP_TRACKERS) < set(rows)
    assert all(tracker_book.canonical(url) == url for url in rows)


def test_snapshot_and_route_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    data = magnet_sources.settings_snapshot()
    assert data["search_link_limit"] == magnet_sources.MAX_SEARCH_LINKS and len(data["search_links"]) == 8
    assert set(data["policy"]["trackers"]) <= set(data["tracker_catalogue"])
    for method in ("get", "post"):
        assert api_spec.ROUTE_CAPABILITIES[("/api/settings/magnets", method)] == "room:host"
    schema = api_spec.SCHEMAS["MagnetSettings"]["properties"]["search_links"]
    assert schema["maxItems"] == magnet_sources.MAX_SEARCH_LINKS
    assert schema["items"]["properties"]["url"]["maxLength"] == magnet_sources.MAX_LINK_URL


def test_guests_share_only_ticked_links_and_cannot_edit_them(tmp_path, monkeypatch):
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    magnet_sources.SearchLinks().save([_link(guests=True),
                                       _link(url="https://example.org/off?q={query}", on=False, guests=True)])
    find_extras.Features().save({"seasons": False})
    Store(tmp_path / "find-daily.json").write({"releases": [{"title": "Fixture", "date": "2026-12-01"}],
                                               "sources": {"Wikidata": False}, "upstream": {"commit": "a" * 12},
                                               "attempt": 1})
    shared = magnet_sources.shared_snapshot()
    assert shared["search_links"] == [{"name": "Mine", "url": "https://example.org/s?q={query}", "on": True}]
    assert shared["find_features"]["seasons"] is False and "health" not in shared["find_features"]
    assert shared["find_daily"] == {"releases": [{"title": "Fixture", "date": "2026-12-01"}]}
    assert set(shared) == {"search_links", "find_features", "find_daily"}
    assert Store(tmp_path / "find-daily.json").read()["attempt"] == 1, "a guest read starts no source check"
    assert magnet_sources.SearchLinks().read()[1]["on"] is False, "a saved choice is kept"
    assert api_spec.ROUTE_CAPABILITIES[("/api/find/links", "get")] == "link:search"
    assert ("/api/find/links", "post") not in api_spec.ROUTE_CAPABILITIES


@pytest.mark.parametrize("flag", [{}, {"guests": False}])
def test_an_owner_address_never_reaches_guests_until_ticked_for_them(tmp_path, monkeypatch, flag):
    """#9139: a private search address may carry a passkey, so neither it nor its name is served."""
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    name, url = magnet_sources.DEFAULT_SEARCH_LINKS[0]
    private = {"name": "Private club", "url": "https://private.example/s?passkey=abc123&q={query}", "on": True}
    edited = {"name": name, "url": url + "&passkey=abc123", "on": True}  # an edited pre-filled address
    public = {"name": name, "url": url, "on": True}
    magnet_sources.SearchLinks().save([{**private, **flag}, {**edited, **flag}, public])
    assert magnet_sources.shared_snapshot()["search_links"] == [public]
    assert [row["guests"] for row in magnet_sources.SearchLinks().read()] == [False, False, True]
    magnet_sources.SearchLinks().save([{**private, "guests": True}, {**public, "guests": False}])
    assert magnet_sources.shared_snapshot()["search_links"] == [private]
