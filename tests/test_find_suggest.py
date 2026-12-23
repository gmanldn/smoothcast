"""Find search completion (#8909): local rows, Wikidata gating, route policy and combobox."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

import catalogue_https
import find_suggest
import headless_owner
import headless_portal
from test_portal import PIN, PortalRig, decode
from test_portal_live_external import ExternalRoom, sync_playwright

# Trimmed from the live prefix search: most hits are not films.
WIKIDATA = {"search": [
    {"label": "Alie", "description": "female given name"},
    {"label": "Alien: Isolation", "description": "2014 first-person survival horror stealth game"},
    {"label": "Alien Ant Farm", "description": "American musical group; rock band"},
    {"label": "Alien Huang", "description": "Taiwanese singer and actor (1983-2020)"},
    {"label": "Alien: Covenant", "description": "2017 film directed by Ridley Scott"},
    {"label": "Alien Nation", "description": "American television series"},
    {"label": "Alien film series", "description": "1979-2024 film series"},
]}
LIBRARY = {"groups": [
    {"type": "songs", "items": [{"title": "Alien Sunset", "year": 2001}]},
    {"type": "films", "items": [{"title": "Aliens", "year": 1986}, {"title": "Unrelated", "year": 1990}]},
]}


class Catalogue:
    def __init__(self, reply=WIKIDATA):
        self.urls, self.reply = [], reply

    def __call__(self, url):
        catalogue_https.endpoint(url)
        self.urls.append(url)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _equip(server, *, enabled=True):
    catalogue = Catalogue()
    server.library_search = lambda query, limit, cursor: LIBRARY
    server.find_lookup = lambda query: [{"kind": "film", "title": "Alien", "year": 1979},
                                        {"kind": "episode", "title": "Alien S01E01", "year": 2025}]
    server.title_lookup_enabled = lambda: enabled
    server.find_suggest_fetch = catalogue
    return catalogue


@pytest.fixture
def rig():
    rig = PortalRig()
    yield rig
    rig.close()


def _ask(rig, body, *, csrf=True, session=None):
    token, secret, _ = session or rig.server.login("127.0.0.1", PIN, "Host")
    status, raw, _ = rig.request("POST", "/api/find/suggest", body, cookie=f"sc_portal_session={token}",
                                 csrf=secret if csrf else None, origin=f"http://{rig.host}")
    return status, decode(raw)


def test_local_rows_answer_without_any_outbound_call(rig):
    catalogue = _equip(rig.server)
    status, data = _ask(rig, {"q": "alie", "online": False})
    assert status == 200 and data["online"] is True
    assert [(r["title"], r["source"]) for r in data["suggestions"]] == [
        ("Alien Sunset", "library"), ("Aliens", "library"), ("Alien", "catalogue")]
    assert catalogue.urls == []


def test_online_adds_only_films_and_series_through_the_allowlisted_search(rig):
    catalogue = _equip(rig.server)
    status, data = _ask(rig, {"q": "alie", "online": True})
    assert status == 200
    assert [(r["title"], r["kind"], r["year"]) for r in data["suggestions"] if r["source"] == "wikidata"] == [
        ("Alien: Covenant", "film", 2017), ("Alien Nation", "show", None)]
    params = parse_qs(urlsplit(catalogue.urls[0]).query)
    assert params["action"] == ["wbsearchentities"] and params["search"] == ["alie"]


@pytest.mark.parametrize("query", ["al", "  a  ", "artist:Queen", "https://example.com/film", "a:/",
                                   "/home/name/Film.mkv", "C:\\Videos\\film", "me@host.example"])
def test_short_text_filters_and_links_are_never_sent(rig, query):
    catalogue = _equip(rig.server)
    status, _ = _ask(rig, {"q": query, "online": True})
    assert status == 200 and catalogue.urls == []


@pytest.mark.parametrize("publish", [True, False])
def test_the_title_lookup_setting_off_or_unknown_sends_nothing(rig, publish):
    catalogue = _equip(rig.server, enabled=False)
    if not publish:
        del rig.server.title_lookup_enabled
    status, data = _ask(rig, {"q": "alie", "online": True})
    assert status == 200 and data["online"] is False and data["suggestions"]
    assert catalogue.urls == []


def test_the_headless_host_publishes_the_live_title_lookup_setting():
    owner = headless_owner.HeadlessOwner()
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda _: None)
    served = headless_portal.HostedPortal(host, ("127.0.0.1", 0), PIN)
    try:
        host.cfg["external_title_duration_lookup"] = False
        assert served.server.title_lookup_enabled() is False
        host.cfg["external_title_duration_lookup"] = True
        assert served.server.title_lookup_enabled() is True
    finally:
        served.close()


def test_route_needs_csrf_and_has_its_own_rate_budget(rig):
    catalogue = _equip(rig.server)
    assert _ask(rig, {"q": "alie", "online": True}, csrf=False)[0] == 403
    assert catalogue.urls == []
    session = rig.server.login("127.0.0.1", PIN, "Host")
    statuses = {_ask(rig, {"q": "alie"}, session=session)[0] for _ in range(30)}
    assert statuses == {200, 429}
    participant = rig.server.session_participant(session[0])
    assert rig.server.request_limiter.retry_after(participant, "read") == 0


def test_a_newer_request_cancels_the_older_one_and_failures_give_no_rows():
    lookups = find_suggest.Lookups()
    url, newer = find_suggest.wikidata_url("alie"), find_suggest.wikidata_url("alien")
    seen = []

    def fetch_for(cancelled):
        def fetch(_url):
            seen.append(cancelled())
            lookups.search("s", newer, lambda _: lambda _u: WIKIDATA)
            seen.append(cancelled())
            raise TimeoutError("catalogue request cancelled")
        return fetch

    assert lookups.search("s", url, fetch_for) == []
    assert seen == [False, True]


def test_outbound_lookups_are_rate_bounded_and_cached():
    lookups, catalogue = find_suggest.Lookups(clock=lambda: 0.0), Catalogue()
    for number in range(10):
        lookups.search("s", find_suggest.wikidata_url(f"alien {number}"), lambda _: catalogue)
    assert len(catalogue.urls) == 6
    assert lookups.search("s", find_suggest.wikidata_url("alien 0"), lambda _: catalogue)
    assert len(catalogue.urls) == 6


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            instance = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        yield instance
        instance.close()


@pytest.mark.parametrize("width", [390, 1180])
def test_combobox_keyboard_and_pointer_choose_a_title_and_search(browser, width):
    room = ExternalRoom()
    _equip(room.rig.server)
    context = browser.new_context(viewport={"width": width, "height": 900})
    try:
        page = context.new_page()
        page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
        page.locator("#name").fill("Owner")
        page.locator("#loginForm button").click()
        page.locator("#dashboard").wait_for()
        page.locator('nav a[href="#findPanel"]').click()
        box, options = page.locator("#findInput"), page.locator("#findSuggest [role=option]")
        box.press_sequentially("alie")
        options.filter(has_text="Alien: Covenant").wait_for()
        assert box.get_attribute("aria-expanded") == "true"
        box.press("ArrowDown")
        assert box.get_attribute("aria-activedescendant") == "findSuggest0"
        assert options.first.get_attribute("aria-selected") == "true"
        box.press("Escape")
        assert box.input_value() == "alie" and box.get_attribute("aria-expanded") == "false"
        box.press("ArrowDown")
        options.filter(has_text="Alien: Covenant").click()
        assert box.input_value() == "Alien Covenant"
        assert page.locator("#findSuggest").is_hidden()
        assert box.evaluate("node => document.activeElement === node")
    finally:
        context.close()
        room.close()


def test_cached_uploads_of_one_film_do_not_crowd_out_the_real_one():
    """#8924: five torrent-derived years of one film became five suggestions."""
    def row(title, year, source):
        return {"title": title, "year": year, "kind": "film", "source": source}

    local = [row("Robin Hood Prince of Thieves", 2012, "catalogue"),
             row("Robin Hood, Prince of Thieves", 2010, "catalogue"),
             row("Robin Hood - Prince of Thieves", 2026, "catalogue")]
    online = [row("Robin Hood: Prince of Thieves", 1991, "wikidata")]
    assert [r["year"] for r in find_suggest.merge(local, online)] == [1991]
    assert [r["year"] for r in find_suggest.merge(local, [])] == [2012]
