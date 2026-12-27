"""A show's episodes in the real room page: seasons, playable rows, whole seasons to Up Next (#9328).

Real headless Chromium against the loopback room harness, with the real search engine over a
fixture library of two shows and one film. No receiver. Run with ``SMOOTHCAST_BROWSER_SMOKE=1``.
"""
from __future__ import annotations

import pytest

expect = pytest.importorskip("playwright.sync_api").expect

import browser_journeys
import library_index_v2 as li
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, RoomHost, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


def ep(show, season, episode, title):
    return {"title": title, "show": show, "season": season, "episode": episode}


LIBRARY = [
    ep("The Long Night", 1, 2, "The Crossing"), ep("The Long Night", 1, 1, "Arrival"),
    ep("The Long Night", 1, 3, "Low Tide"), ep("The Long Night", 2, 1, "A New Shore"),
    ep("The Long Night", 0, 1, "Behind the Scenes"),
    ep("Long Division", 1, 1, "Remainders"), ep("Long Division", 1, 2, "Carry the One"),
    {"title": "The Long Goodbye", "year": 1973},
]


class QueueHost(RoomHost):
    """RoomHost that records library adds the way the real host queues them."""

    def __init__(self, paths):
        super().__init__(paths)
        self.added: list[str] = []
        self.refuse_after: int | None = None

    def dispatch(self, action, payload):
        if action == "queue_add_key":
            with self._lock:
                if self.refuse_after is not None and len(self.added) >= self.refuse_after:
                    from portal_errors import PortalRequestError
                    raise PortalRequestError(409, "Up Next is full.")
                self.added.append(payload["key"])
                self._changed()
                return {"message": "Added to the queue."}
        return super().dispatch(action, payload)


MARATHON = [ep("Marathon", 1 + n // 60, 1 + n % 60, f"Leg {n + 1}") for n in range(130)]


@pytest.fixture
def library_rows():
    return LIBRARY


@pytest.fixture
def house(monkeypatch, tmp_path, library_rows):
    monkeypatch.setattr(browser_journeys, "RoomHost", QueueHost)
    index = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=lambda p: {})
    keys = {}
    for i, spec in enumerate(library_rows):
        entry = {c: None for c in li.ENTRY_COLUMNS}
        entry.update(content_key=f"qh:{i:032d}", folder_id="f_1", rel_path=f"{i}.mkv", kind="video",
                     size=1, mtime_ns=1, ino=str(i))
        entry.update(spec)
        entry["sort_title"] = entry["title"].casefold()
        index._upsert(entry, None)
        keys[spec["title"]] = entry["content_key"]
    room = Room([])
    asked: list[str] = []

    def library(text, limit):
        asked.append(text)
        return iter([("results", {**index.search(text, limit), "pending_origins": []}), ("done", {})])

    room.server.library_search_stream = library
    room.server.library_search = index.search
    yield room, keys, asked
    room.close()


def _find(guest, text):
    page = guest.page
    page.locator("#findInput").fill(text)
    page.locator("#findInput").press("Enter")


def _season(page, name):
    return page.locator(f'ul.find-list[aria-label="The Long Night, {name}"]')


def test_two_shows_and_a_film_group_correctly_and_a_show_opens_into_seasons(house):
    room, keys, asked = house
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("findPanel")
        page = g.page
        _find(g, "long")
        shows = page.locator('ul.find-list[aria-label="Shows"] > li')
        expect(shows).to_have_count(2, timeout=10000)
        expect(page.locator('ul.find-list[aria-label="Films"] > li strong')).to_have_text(["The Long Goodbye"])
        night = shows.filter(has_text="The Long Night")
        expect(shows.filter(has_text="Long Division").locator(".muted").first).to_have_text("2 episodes")
        expect(night.locator(".muted").first).to_have_text("5 episodes")
        assert page.locator(".season-head").count() == 0          # two shows: no episode list yet
        night.get_by_role("button", name="Show episodes of The Long Night").click()
        expect(page.locator("#findInput")).to_have_value('show:"The Long Night"')
        expect(page.locator(".season-head h4")).to_have_text(["Season 1", "Season 2", "Specials"], timeout=10000)
        expect(_season(page, "Season 1").locator("li strong")).to_have_text(
            ["E01 · Arrival", "E02 · The Crossing", "E03 · Low Tide"])
        expect(_season(page, "Season 2").locator("li strong")).to_have_text(["E01 · A New Shore"])
        expect(_season(page, "Specials").locator("li strong")).to_have_text(["E01 · Behind the Scenes"])
        assert page.get_by_text("Remainders").count() == 0 and page.get_by_text("The Long Goodbye").count() == 0
        expect(page.get_by_role("heading", name="Episodes of The Long Night")).to_be_visible()
        assert page.locator('ul.find-list[aria-label="Shows"]').count() == 0      # no redundant show row
        assert asked[-1] == 'show:"The Long Night"'
        row = _season(page, "Season 1").locator("li").nth(1)
        row.get_by_role("button", name="Add E02 · The Crossing to Up Next").click()
        wait_until(lambda: room.app.added == [keys["The Crossing"]], "one episode queued", timeout=15.0, pump=page)
        g.assert_clean()


def test_add_season_queues_every_episode_in_viewing_order_and_reports_it(house):
    room, keys, _asked = house
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (390, 844))
        g.open("findPanel")
        page = g.page
        _find(g, 'show:"The Long Night"')
        button = page.get_by_role("button", name="Add Season 1 of The Long Night to Up Next")
        expect(button).to_be_visible(timeout=10000)
        box = button.bounding_box()
        assert box["height"] >= 44 and box["x"] >= 0 and box["x"] + box["width"] <= 390
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        button.click()
        wait_until(lambda: len(room.app.added) == 3, "three episodes queued", timeout=20.0, pump=page)
        assert room.app.added == [keys["Arrival"], keys["The Crossing"], keys["Low Tide"]]
        status = page.locator(".season-head + p.field-hint").first
        expect(status).to_have_text("Added 3 episodes to Up Next.", timeout=8000)
        expect(button).to_have_text("Season added")
        expect(button).to_be_disabled()
        g.assert_clean()


def test_a_refusal_part_way_says_how_far_it_got_and_can_be_retried(house):
    room, keys, _asked = house
    room.app.refuse_after = 2
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("findPanel")
        page = g.page
        _find(g, 'show:"The Long Night"')
        button = page.get_by_role("button", name="Add Season 1 of The Long Night to Up Next")
        expect(button).to_be_visible(timeout=10000)
        button.click()
        status = page.locator(".season-head + p.field-hint").first
        expect(status).to_have_text("Added 2 of 3. Up Next is full.", timeout=15000)
        assert room.app.added == [keys["Arrival"], keys["The Crossing"]]
        expect(button).to_be_enabled()
        expect(button).to_have_text("Add season to Up Next")


@pytest.mark.parametrize("library_rows", [MARATHON])
def test_a_long_show_loads_the_rest_in_order_with_one_press(house):
    room, _keys, _asked = house
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("findPanel")
        page = g.page
        _find(g, 'show:"Marathon"')
        rows = page.locator('ul.find-list[aria-label^="Marathon, "] > li')
        expect(rows).to_have_count(50, timeout=10000)           # the first page
        expect(page.locator(".season-head h4")).to_have_text(["Season 1"])
        more = page.get_by_role("button", name="Show more episodes")
        more.click()
        expect(rows).to_have_count(130, timeout=10000)
        expect(page.locator(".season-head h4")).to_have_text(["Season 1", "Season 2", "Season 3"])
        expect(page.locator(".season-head .muted")).to_have_text(["60 episodes", "60 episodes", "10 episodes"])
        titles = rows.locator("strong").all_text_contents()
        assert titles == [f"E{1 + n % 60:02d} · Leg {n + 1}" for n in range(130)]
        assert page.get_by_role("button", name="Show more episodes").count() == 0     # nothing left to load
        g.assert_clean()
