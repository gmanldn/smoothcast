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
        if "gsrsort=" in url:  # the film-only search has its own envelope
            return {"batchcomplete": ""}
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
    lookups, catalogue = find_suggest.Lookups(clock=lambda: 0.0, sleep=lambda _: None), Catalogue()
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
        box.click()  # waits for the pane to open; letters typed before that are lost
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


def _page(index, label, description):
    terms = {"description": [description]}
    if label:
        terms["label"] = [label]
    return {"title": f"Q{index}", "index": index, "entityterms": terms}


def test_a_fragment_the_mixed_search_misses_is_completed_by_the_film_only_search(rig):
    """#8927: twenty mixed hits held no film, so "alie" never offered Alien."""
    catalogue = _equip(rig.server)
    rig.server.library_search = lambda query, limit, cursor: {}
    rig.server.find_lookup = lambda query: []
    english = {"query": {"pages": {
        "2": _page(2, "", "1979 film by Ridley Scott"),
        "1": _page(1, "Aliens", "1986 film by James Cameron"),
        "3": _page(3, "Species", "1995 film with an alien")}}}
    shared = {"query": {"pages": {"2": _page(2, "Alien", "1979 film by Ridley Scott")}}}

    def fetch(url):
        catalogue(url)
        if "gsrsort=" not in url:
            return {"search": WIKIDATA["search"][:1]}
        return shared if "wbetlanguage=mul" in url else english

    rig.server.find_suggest_fetch = fetch
    status, data = _ask(rig, {"q": "Alie", "online": True})
    assert status == 200
    assert [(r["title"], r["year"]) for r in data["suggestions"]] == [("Aliens", 1986), ("Alien", 1979)]
    sent = [parse_qs(urlsplit(url).query) for url in catalogue.urls[1:]]
    assert {p["gsrsearch"][0] for p in sent} == {"alie* haswbstatement:P31=Q11424"}
    assert sorted(p["wbetlanguage"][0] for p in sent) == ["en", "mul"]


def test_the_film_only_search_is_skipped_when_films_are_plentiful_and_survives_failures(rig):
    catalogue = _equip(rig.server)
    catalogue.reply = {"search": [{"label": f"Alien {n}", "description": "1999 film"} for n in range(3)]}
    assert _ask(rig, {"q": "alie", "online": True})[0] == 200
    assert len(catalogue.urls) == 1

    def fail(_url):
        raise TimeoutError("slow")

    url = find_suggest.wikidata_url("alie")

    def films_down(film_url):
        return fail(film_url) if "gsrsort=" in film_url else {"search": catalogue.reply["search"][:1]}

    rows = find_suggest.Lookups().search("s", url, lambda _: films_down, "alie")
    assert [row["title"] for row in rows] == ["Alien 0"]


def test_typed_operators_never_reach_the_film_only_search():
    url = find_suggest.film_prefix_urls('"Godf" OR -incategory~ *')[0]
    assert parse_qs(urlsplit(url).query)["gsrsearch"] == [
        "godf or incategory* haswbstatement:P31=Q11424"]
    base = find_suggest.film_prefix_urls("alie")[0]
    for old, new in (("incoming_links_desc", "random"), ("alie%2A", "alie"),
                     ("alie%2A", "Alie%2A"), ("alie%2A", "-alie%2A"), ("alie%2A", "a%7Cb%2A")):
        with pytest.raises(ValueError):
            catalogue_https.endpoint(base.replace(old, new))


def test_the_film_fill_leaves_the_main_search_its_budget_while_someone_types():
    """#9297: two film reads a keystroke emptied the bucket, so the finished title got nothing."""
    now = [0.0]
    lookups = find_suggest.Lookups(clock=lambda: now[0], sleep=lambda _: None)
    main, films = [], []

    def fetch(url):
        if "gsrsort=" in url:
            films.append(url)
            return {"query": {"pages": {}}}
        main.append(url)
        return {"search": WIKIDATA["search"][:1]}

    typed = ["godfather"[:n] for n in range(3, 10)]
    for text in typed:  # a steady typist: each pause is just long enough for the page to ask
        lookups.search("s", find_suggest.wikidata_url(text), lambda _: fetch, text)
        now[0] += 0.33
    assert main == [find_suggest.wikidata_url(text) for text in typed]
    assert films, "the film-only fill-in still runs"
    for number in range(20):  # and it stays bounded
        text = f"other {number}"
        lookups.search("s", find_suggest.wikidata_url(text), lambda _: fetch, text)
    assert len(films) <= 12


@pytest.mark.parametrize("title", ["alien", "jurassic", "the godfather"])
def test_the_finished_word_gets_its_film_fill_at_a_steady_typing_pace(title):
    """#9297: a refused fill-in spent a token, so only the first two prefixes were ever filled."""
    now, typing = [0.0], [True]
    lookups = find_suggest.Lookups(
        clock=lambda: now[0],
        # While someone types, the next key supersedes a waiting read before time passes.
        sleep=lambda seconds: None if typing[0] else now.__setitem__(0, now[0] + seconds))
    main, films = [], []

    def fetch(url):
        if "gsrsort=" in url:
            films.append(url)
            return {"query": {"pages": {}}}
        main.append(url)
        return {"search": []}

    typed = [title[:size] for size in range(3, len(title) + 1) if title[size - 1] != " "]
    for text in typed:
        typing[0] = text != typed[-1]
        lookups.search("s", find_suggest.wikidata_url(text), lambda _: fetch, text)
        now[0] += 0.33
    assert main[-1] == find_suggest.wikidata_url(title)
    assert sorted(films[-2:]) == sorted(find_suggest.film_prefix_urls(title))  # read in parallel


def test_a_superseded_wait_for_budget_leaves_without_spending():
    newer = []

    def supersede(_seconds):
        if not newer:
            newer.append(lookups.search("s", find_suggest.wikidata_url("alien 0"), lambda _: catalogue))

    lookups, catalogue = find_suggest.Lookups(clock=lambda: 0.0, sleep=supersede), Catalogue()
    for number in range(6):  # empties the main budget; "alien 0" stays cached
        lookups.search("s", find_suggest.wikidata_url(f"alien {number}"), lambda _: catalogue)
    assert lookups.search("s", find_suggest.wikidata_url("alien 9"), lambda _: catalogue) == []
    assert newer[0] and len(catalogue.urls) == 6


@pytest.mark.parametrize("index", [None, "2", {}])
def test_a_film_with_a_non_numeric_provider_index_ranks_last(index):
    def page(position, label):
        return {"index": position, "entityterms": {"label": [label], "description": ["1979 film"]}}

    pages = {"1": page(index, "Alien"), "2": page(40, "Aliens")}  # sparse ranks exceed the page count
    rows = find_suggest.film_prefix_rows("alie", pages)
    assert [row["title"] for row in rows] == ["Aliens", "Alien"]


def test_the_film_only_pair_waits_for_two_free_slots():
    lookups, sent = find_suggest.Lookups(), []

    def fetch(url):
        sent.append(url)
        return {"search": []}

    assert lookups._slots.acquire(blocking=False)  # another lookup is in flight
    try:
        assert lookups.search("s", find_suggest.wikidata_url("alie"), lambda _: fetch, "alie") == []
        assert len(sent) == 1
        assert lookups._slots.acquire(blocking=False)  # nothing was left held
        lookups._slots.release()
    finally:
        lookups._slots.release()


def test_slow_film_only_reads_leave_the_main_search_its_slots():
    """#9346: another session's film-only pair held both slots, so a main lookup got nothing."""
    lookups = find_suggest.Lookups()
    assert lookups._slots.acquire(blocking=False) and lookups._slots.acquire(blocking=False)
    try:
        found = lookups.search("s", find_suggest.wikidata_url("alien"), lambda _: Catalogue(), "alien")
        assert found
    finally:
        lookups._slots.release()
        lookups._slots.release()


def test_each_read_gets_its_own_deadline_after_waiting_for_budget(monkeypatch):
    """#9346: one deadline for both reads left the film-only read too little time."""
    import types
    import portal_external_art
    import portal_find_suggest

    now, deadlines = [0.0], []
    monkeypatch.setattr(portal_find_suggest.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(portal_external_art, "_fetcher",
                        lambda _provider, _cancelled, deadline: deadlines.append(deadline))

    class Waited:
        def search(self, _key, _url, fetch_for, _query):
            fetch_for(lambda: False)
            now[0] = 2.0  # the wait for the film-only budget
            fetch_for(lambda: False)
            return []

    server = types.SimpleNamespace(_session_key=lambda _token: "s", find_suggest_lookups=Waited())
    handler = types.SimpleNamespace(server=server, _cookie_token=lambda: "t")
    portal_find_suggest._remote(handler, "alien")
    assert deadlines == [3.0, 5.0]
