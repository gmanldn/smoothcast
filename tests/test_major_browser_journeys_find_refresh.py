"""#9428/#9443/#9451/#10102/#10107: streamed Find refresh and held rows in a real headless browser.

The real ``CommandProvider.search_magnets`` answers the real progressive route; only
the host's addons (registry and lane), the source policy and the tracker work are
replaced, so no catalogue, peer or download is contacted. Every later search is made
by a guest with a fresh page, so a row it sees can only have come from the host.
Run through ``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

import json
import threading

import pytest

import link_acquisition as la
import magnet_cache
from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              SKIP_UNLESS_BROWSER_SMOKE]

SILENT = "Incomplete search: Your addons did not answer. Try again shortly."
BUSY = "Incomplete search: Magnet search is busy. Try again shortly."
PARTIAL = "Incomplete search: one of the addons did not answer."


def _row(n: int, title: str) -> dict:
    return {"id": f"{n:040x}", "title": title, "kind": "film", "source": "Fixture addon",
            "seeders": None, "seed_provenance": "unknown"}


OLD = _row(1, "Sintel 2010")
NEW = _row(2, "Sintel 2012")
LIVE = _row(3, "Sintel 2013")


REAL_LANE = la.CommandProvider._addon_lane   # the fixture below replaces it


class Addons:
    """What the host's addons answer next; ``release`` holds a reply in flight."""

    def __init__(self) -> None:
        self.answer: tuple[list[dict], bool] = ([OLD], True)
        self.release = threading.Event()
        self.release.set()
        self.asked = 0
        self.live: list[dict] = []   # rows an addon reports before the whole search ends

    def lane(self, on_source):
        def join():
            self.asked += 1
            if self.live and on_source is not None:
                on_source("Fixture addon", [dict(row) for row in self.live])
            assert self.release.wait(15), "test never released the addons"
            rows, complete = self.answer
            return [dict(row) for row in rows], complete
        return join


class Provider(la.CommandProvider):
    """The production search over fake addons; the machine's tools are never looked for."""

    def __init__(self) -> None:
        self.kinds = frozenset({"magnet"})
        self.tools = {"magnet": "fixture"}
        self.probe = None
        self.launcher = self.search_curl = "fixture"
        self.playback_state = None

    def search_available(self) -> bool:
        return False

    def magnet_search_available(self) -> bool:
        return True


@pytest.fixture
def addons(monkeypatch, tmp_path):
    fake = Addons()
    addon = {"url": "https://streams.example.org/manifest.json", "on": True, "manifest": {
        "id": "x", "name": "Fixture", "version": "", "search": [],
        "stream": {"types": ["movie"], "prefixes": []}}}
    policy = dict(la.magnet_sources.DEFAULT_POLICY, trackers=[])
    monkeypatch.setattr(la, "_MAGNET_CACHE", magnet_cache.Cache())
    # "Sintel" is also a pinned publisher title (#10379): these journeys are about the addons alone.
    monkeypatch.setattr(la, "_WEBTORRENT_FILMS", ())
    monkeypatch.setattr(la.stremio_addons.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(la.stremio_addons.Registry, "active", lambda self: [addon])
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(policy))
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: None)
    monkeypatch.setattr(la.CommandProvider, "_addon_lane", lambda self, text, rows, cancelled, on_source, cap: fake.lane(on_source))
    yield fake
    fake.release.set()


def _room() -> Room:
    room = Room([])
    room.server.link_readiness_provider = Provider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    return room


def _ask(browser, room: Room, name: str, width: int = 390) -> Guest:
    """A guest who has never seen a result asks for the title."""
    guest = Guest(browser, room, name, (width, 844))
    guest.open("findPanel")
    guest.page.locator("#findInput").fill("Sintel")
    guest.page.locator("#magnetSearch").click()
    return guest


def _titles(guest: Guest) -> list[str]:
    """Every result title on screen: the final groups and the in-flight stream list."""
    return guest.page.locator(
        "#magnetResults .queue-item strong, .find-progress-results:not([hidden]) .queue-item strong"
    ).all_inner_texts()


def _shows(guest: Guest, titles: list[str]) -> None:
    wait_until(lambda: _titles(guest) == titles, f"rows {titles}", pump=guest.page)


def _status(guest: Guest, text: str) -> str:
    status = guest.page.locator("#magnetSearchStatus")
    status.filter(has_text=text).wait_for(timeout=8000)
    return status.inner_text()


@pytest.mark.parametrize("width", [320, 1440])
def test_a_repeat_search_streams_held_rows_first_and_then_the_fresh_answer(addons, width):
    room = _room()
    try:
        with chromium() as browser:
            ann = _ask(browser, room, "Ann", width)
            _shows(ann, [OLD["title"]])
            addons.answer = ([NEW], True)
            addons.release.clear()
            ben = _ask(browser, room, "Ben", width)
            _shows(ben, [OLD["title"]])
            wait_until(lambda: addons.asked == 2, "the addons to be asked again", pump=ben.page)
            addons.release.set()
            _shows(ben, [NEW["title"]])
            assert "Incomplete search" not in _status(ben, "1 magnet result.")
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("case", ["silent", "busy", "partial"])
def test_a_refresh_that_did_not_finish_is_marked_incomplete_and_says_why(addons, case):
    room = _room()
    held_slot = False
    try:
        with chromium() as browser:
            ann = _ask(browser, room, "Ann")
            _shows(ann, [OLD["title"]])
            if case == "busy":
                la._take_search_slot()
                held_slot = True
            else:
                addons.answer = ([], False) if case == "silent" else ([NEW], False)
            ben = _ask(browser, room, "Ben")
            note = {"silent": SILENT, "busy": BUSY, "partial": PARTIAL}[case]
            status = _status(ben, note)
            _shows(ben, [NEW["title"] if case == "partial" else OLD["title"]])
            assert "1 magnet result." in status and "Copy a magnet" in status, status
            if case != "partial":
                assert PARTIAL not in status, "busy and silent are not one addon's failure"
            assert addons.asked == (1 if case == "busy" else 2)
            assert ben.http_errors == []
            ben.assert_clean()
    finally:
        if held_slot:
            la._release_search_slot()
        room.close()


def test_a_complete_empty_refresh_stops_the_older_answer_being_replayed(addons):
    room = _room()
    try:
        with chromium() as browser:
            ann = _ask(browser, room, "Ann")
            _shows(ann, [OLD["title"]])
            addons.answer = ([], True)
            ben = _ask(browser, room, "Ben")
            _status(ben, "No magnets returned.")
            _shows(ben, [])
            addons.release.clear()
            addons.live = [LIVE]
            cat = _ask(browser, room, "Cat")
            # The stream is ordered and held rows are sent before the addons are asked,
            # so once the live row is on screen a held one would be there too.
            _shows(cat, [LIVE["title"]])
            addons.release.set()
            _status(cat, "No magnets returned.")
            assert _titles(cat) == []
            ben.assert_clean()
            cat.assert_clean()
    finally:
        room.close()


def _copies(button) -> int:
    """Click *button* and count the copies it starts. A live one copies during its own click,
    so two painted frames later nothing can still come."""
    return button.evaluate("""button => new Promise(done => {
        const copy = window.copyField;
        let copies = 0;
        window.copyField = field => { copies += 1; return copy(field); };
        button.click();
        requestAnimationFrame(() => requestAnimationFrame(() => {
            window.copyField = copy;
            done(typeof copy === "function" ? copies : "the page no longer copies through copyField");
        }));
    })""")


def _slot_free() -> bool:
    if not la._MAGNET_SEARCH_SLOT.acquire(blocking=False):
        return False
    la._MAGNET_SEARCH_SLOT.release()
    return True


def test_a_quick_addon_s_magnet_can_be_copied_while_slower_addons_are_still_asked(addons, monkeypatch):
    """#9451: the real addon lane and parsers; only the HTTPS fetch is a fixture."""
    names = ("quick", "slow", "slowest")
    ids = {name: digit * 40 for name, digit in zip(names, "abc")}
    titles = dict(zip(names, ("Sintel 2010", "Sintel 2012", "Sintel 2013")))
    gates = {name: threading.Event() for name in names}
    gates["quick"].set()
    installed = [{"url": f"https://{name}.example.org/manifest.json", "on": True, "manifest": {
        "id": name, "name": name, "version": "", "search": [("movie", "top")] if name == "quick" else [],
        "stream": {"types": ["movie"], "prefixes": []}}} for name in names]

    def fetch(launcher, curl, url, *args, **kwargs):
        name = url.split("//")[1].split(".")[0]
        if "/catalog/" in url:
            other = "Tears" in url
            return json.dumps({"metas": [{"id": "tt2285752" if other else "tt1727587",
                                          "name": "Tears of Steel" if other else "Sintel"}]}).encode()
        assert "/stream/" in url, url
        if "tt2285752" in url:
            return json.dumps({"streams": [{"infoHash": "d" * 40, "title": "Tears of Steel"}]}).encode()
        assert gates[name].wait(6), f"test never released {name}"
        return json.dumps({"streams": [{"infoHash": ids[name], "title": titles[name]}]}).encode()

    monkeypatch.setattr(la.CommandProvider, "_addon_lane", REAL_LANE)
    monkeypatch.setattr(la.stremio_addons.Registry, "active", lambda self: installed)
    monkeypatch.setattr(la, "_https_fetch", fetch)
    room = _room()
    try:
        with chromium() as browser:
            ann = _ask(browser, room, "Ann")
            _shows(ann, ["Sintel 2010"])
            first = ann.page.locator(".find-progress-results .queue-item").first
            assert first.locator("input").input_value() == "magnet:?xt=urn:btih:" + ids["quick"]
            first.get_by_role("button", name="Copy magnet").click()
            _status(ann, "Magnet copied.")
            assert not gates["slow"].is_set() and not gates["slowest"].is_set()

            before = first.bounding_box()
            gates["slow"].set()
            _shows(ann, ["Sintel 2010", "Sintel 2012"])   # added below; nothing already shown moves
            after = first.bounding_box()
            assert (after["x"], after["y"]) == (before["x"], before["y"])
            assert not gates["slowest"].is_set()

            gates["slowest"].set()
            assert "Incomplete search" not in _status(ann, "3 magnet results.")
            assert sorted(_titles(ann)) == sorted(titles.values())
            assert ann.http_errors == []
            ann.assert_clean()

            # A new question withdraws the old one's rows, and a copy button kept from them is dead.
            for name in ("slow", "slowest"):
                gates[name].clear()
            la._MAGNET_CACHE = magnet_cache.Cache()   # the fixture restores it; ask the addons afresh
            ben = _ask(browser, room, "Ben")
            _shows(ben, ["Sintel 2010"])
            stale = ben.page.locator(".find-progress-results").get_by_role("button", name="Copy magnet").element_handle()
            ben.page.locator("#findInput").fill("Tears of Steel")
            _shows(ben, [])
            assert _copies(stale) == 0
            assert stale.evaluate("button => button.textContent") == "Copy magnet"
            for gate in gates.values():
                gate.set()
            wait_until(_slot_free, "the withdrawn search to end", pump=ben.page)
            ben.page.locator("#magnetSearch").click()
            _shows(ben, ["Tears of Steel"])
            ben.assert_clean()
    finally:
        for gate in gates.values():
            gate.set()
        room.close()


@pytest.mark.parametrize("answered", [True, False], ids=["finished-search", "addons-still-asked"])
def test_a_copy_button_from_an_earlier_session_is_dead(addons, answered):
    """#9451: a removed guest's old button copies nothing, before or after joining again."""
    if not answered:
        addons.live = [LIVE]
        addons.release.clear()
    title = (OLD if answered else LIVE)["title"]
    room = _room()
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: False
            ann = _ask(browser, room, "Ann")
            _shows(ann, [title])
            shown = "#magnetResults" if answered else ".find-progress-results"
            old = ann.page.locator(shown).get_by_role("button", name="Copy magnet").element_handle()
            assert _copies(old) == 1, "the button must work in its own session"

            assert ann.http_errors == [], "nothing is refused while the session lives"
            token = next(c["value"] for c in ann.context.cookies() if c["name"] == "sc_portal_session")
            assert room.server.revoke_participant(room.server.session_participant(token)) == 1
            ann.page.locator("#error").filter(has_text="Room access expired").wait_for(timeout=15000)
            assert _copies(old) == 0, "copied after the session ended"

            ann.page.locator("#name").fill("Ann")
            ann.page.locator("#loginForm button").click()
            ann.page.locator("#dashboard").wait_for(state="visible", timeout=8000)
            # Whichever poll was due met the ended session: reads are told 401, the transcript's POST 403.
            assert ann.http_errors and all(
                error == "POST /api/transcript -> 403" or (error.startswith("GET ") and error.endswith(" -> 401"))
                for error in ann.http_errors), ann.http_errors
            ann.http_errors.clear()  # from here on every refusal is a fault of the new session
            assert _copies(old) == 0, "copied under the next session"

            # The new session's own search gives buttons that work.
            addons.release.set()
            wait_until(_slot_free, "the first search to end", pump=ann.page)
            ann.open("findPanel")
            ann.page.locator("#findInput").fill("Sintel")
            ann.page.locator("#magnetSearch").click()
            _status(ann, "1 magnet result.")
            fresh = ann.page.locator("#magnetResults").get_by_role("button", name="Copy magnet").element_handle()
            assert _copies(fresh) == 1
            ann.assert_clean()
    finally:
        addons.release.set()
        room.close()


@pytest.mark.parametrize("host", [False, True], ids=["guest", "host"])
def test_the_page_never_says_addons_were_checked_when_none_was_asked_for_torrents(addons, monkeypatch, host):
    """#10463: the real addon search, with counted synthetic replies, read from the visible status line."""
    from playwright.sync_api import expect

    names = {"url": "https://names.example.org/manifest.json", "on": True, "manifest": {
        "id": "names", "name": "names", "version": "", "search": [("movie", "top")], "stream": None}}
    lists = {"url": "https://lists.example.org/manifest.json", "on": True, "manifest": {
        "id": "lists", "name": "lists", "version": "", "search": [], "stream": {"types": ["movie"], "prefixes": []}}}
    series_only = {**lists, "manifest": {**lists["manifest"], "stream": {"types": ["series"], "prefixes": []}}}
    installed, asked, listed = [], [], []

    def fetch(launcher, curl, url, *args, **kwargs):
        asked.append("stream" if "/stream/" in url else "catalog")
        if "/stream/" in url:
            return json.dumps({"streams": listed}).encode()
        return json.dumps({"metas": [{"id": "tt1727587", "name": "Sintel"}] if "Sintel" in url else []}).encode()

    monkeypatch.setattr(la.CommandProvider, "_addon_lane", REAL_LANE)
    monkeypatch.setattr(la.stremio_addons.Registry, "active", lambda self: list(installed))
    monkeypatch.setattr(la, "_https_fetch", fetch)
    room = _room()
    room.server.is_host_client = lambda client: host
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (390, 844))
            guest.open("findPanel")
            counts = guest.page.locator("#magnetAddonAttempts")
            for active, query, requests, said, told in (
                    ([lists], "Sintel", [], "none enabled can look up this title",
                     "1 addon on · Title lookups answered: 0 of 0 · Torrent lists answered: 0 of 0. "
                     "Add or switch on an addon that names titles"),
                    ([names, lists], "Example Novel", ["catalog"], "no matching title",
                     "2 addons on · Title lookups answered: 1 of 1 · Torrent lists answered: 0 of 0. Check the spelling."),
                    ([names, series_only], "Sintel", ["catalog"], "none enabled lists torrents for this kind of title",
                     "Torrent lists answered: 0 of 0. Add an addon that lists torrents for this kind of title"),
                    ([names, lists], "Sintel", ["catalog", "stream"], "answered, no torrents listed",
                     "Torrent lists answered: 1 of 1. Your addons answered")):
                installed[:] = active
                asked.clear()
                guest.page.locator("#findInput").fill(query)
                guest.page.locator("#magnetSearch").click()
                expect(guest.page.locator("#magnetLiveSummary")).to_have_text(
                    "No magnets found · Open films: no matching title · Addons: " + said)
                expect(guest.page.locator("#magnetSearchStatus")).to_contain_text("Addons: " + said)
                assert asked == requests
                if host:
                    expect(counts).to_contain_text(told)
                    expect(counts).to_be_visible()
                else:
                    expect(counts).to_have_count(0)
                wait_until(_slot_free, "the search to end", pump=guest.page)
            # The same search again, now listed: asked afresh, checked, and the old advice is gone.
            listed.append({"infoHash": "a" * 40, "title": "Sintel 2010"})
            asked.clear()
            guest.page.locator("#magnetSearch").click()
            expect(guest.page.locator("#magnetLiveSummary")).to_have_text("1 magnet result")
            expect(guest.page.locator("#magnetSearchStatus")).to_contain_text("Addons: checked")
            assert asked == ["catalog", "stream"]
            expect(counts).to_be_hidden()
            guest.assert_clean()
    finally:
        room.close()


def _real_addons(monkeypatch, fetch, *listing):
    """The real addon lane over one addon that names titles and ``listing`` that list torrents."""
    def addon(name, search, stream):
        return {"url": f"https://{name}.example.org/manifest.json", "on": True, "manifest": {
            "id": name, "name": name, "version": "", "search": search, "stream": stream}}

    def reply(launcher, curl, url, *args, **kwargs):
        if "/stream/" not in url:
            return json.dumps({"metas": [{"id": "tt1727587", "name": "Sintel"}]}).encode()
        return json.dumps({"streams": fetch(url)}).encode()

    active = [addon("names", [("movie", "top")], None),
              *(addon(name, [], {"types": ["movie"], "prefixes": []}) for name in listing)]
    monkeypatch.setattr(la.CommandProvider, "_addon_lane", REAL_LANE)
    monkeypatch.setattr(la.stremio_addons.Registry, "active", lambda self: list(active))
    monkeypatch.setattr(la, "_https_fetch", reply)


@pytest.mark.parametrize("host", [False, True], ids=["guest", "host"])
def test_one_silent_addon_reads_as_partial_and_only_the_host_sees_the_counts(addons, monkeypatch, host):
    """#10463: the addon that answered keeps its row; the one that did not is never called checked."""
    from playwright.sync_api import expect

    def fetch(url):
        if "//silent." in url:
            raise OSError("no reply")
        return [{"infoHash": "a" * 40, "title": "Sintel 2010"}]

    _real_addons(monkeypatch, fetch, "good", "silent")
    room = _room()
    room.server.is_host_client = lambda client: host
    try:
        with chromium() as browser:
            guest = _ask(browser, room, "Ann")
            expect(guest.page.locator("#magnetLiveSummary")).to_have_text(
                "1 magnet result · Search incomplete · Open films: no matching title · Addons: partial")
            expect(guest.page.locator("#magnetSearchStatus")).to_contain_text(PARTIAL)
            expect(guest.page.locator("#magnetResults .queue-item")).to_have_count(1)
            counts = guest.page.locator("#magnetAddonAttempts")
            if host:
                expect(counts).to_be_visible()
                expect(counts).to_have_text(
                    "3 addons on · Title lookups answered: 1 of 1 · Torrent lists answered: 1 of 2. Try again shortly. "
                    "Test in Settings checks an addon's manifest only, not its searches.")
            else:
                expect(counts).to_have_count(0)
            guest.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("answers", [True, False], ids=["addon-answers", "addon-fails"])
def test_a_reviewed_film_can_be_copied_while_an_addon_is_still_asked_and_is_listed_once(addons, monkeypatch, answers):
    """#10382: the built-in film does not wait for a slow addon, repeat its hash or fall with it."""
    from playwright.sync_api import expect

    film = {**OLD, "id": "b" * 40, "title": "Sintel", "source": "Fixture publisher"}

    def fetch(url):
        assert addons.release.wait(15), "test never released the addon"
        if not answers:
            raise OSError("no reply")
        return [{"infoHash": film["id"], "title": "Sintel addon copy"}, {"infoHash": "a" * 40, "title": "Sintel 2010"}]

    _real_addons(monkeypatch, fetch, "slow")
    monkeypatch.setattr(la, "_WEBTORRENT_FILMS", (("Sintel", "sintel", film["id"]),))
    monkeypatch.setattr(la.CommandProvider, "_publisher_results", lambda self, *args: ([dict(film)], True))
    addons.release.clear()
    room = _room()
    try:
        with chromium() as browser:
            guest = _ask(browser, room, "Ann")
            early = guest.page.locator(".find-progress-results").get_by_role("button", name="Copy magnet")
            expect(early).to_have_count(1)
            assert _copies(early.element_handle()) == 1
            addons.release.set()
            rows = guest.page.locator("#magnetResults .queue-item")
            expect(guest.page.locator("#magnetLiveSummary")).to_have_text(
                "2 magnet results" if answers else
                "1 magnet result · Search incomplete · Open films: checked · Addons: incomplete")
            expect(rows).to_have_count(2 if answers else 1)
            expect(rows.filter(has_text="Fixture publisher")).to_have_count(1)
            guest.assert_clean()
    finally:
        addons.release.set()
        room.close()
