"""An album in the real room page: playing order and the whole album to Up Next (#9935).

Real headless Chromium, real search engine over a fixture library. Run with ``SMOOTHCAST_BROWSER_SMOKE=1``.
"""
from __future__ import annotations

import pytest

expect = pytest.importorskip("playwright.sync_api").expect

import browser_journeys
import library_index_v2 as li
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until
from test_show_episodes_browser import QueueHost

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


def song(title, album, track=None, disc=None, artist="ABBA"):
    return {"title": title, "album": album, "track": track, "disc": disc, "artist": artist, "kind": "music"}


LIBRARY = [
    song("Tiger", "Arrival", 9), song("Dancing Queen", "Arrival", 2), song("When I Kissed the Teacher", "Arrival", 1),
    song("Bonus Demo", "Arrival"),
    song("Hey You", "The Wall", 2, 2, "Pink Floyd"), song("In the Flesh?", "The Wall", 1, 1, "Pink Floyd"),
    song("Dancing Queen", "Gold", 1),
]


@pytest.fixture
def house(monkeypatch, tmp_path):
    monkeypatch.setattr(browser_journeys, "RoomHost", QueueHost)
    index = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=lambda p: {})
    keys = {}
    for i, spec in enumerate(LIBRARY):
        entry = {c: None for c in li.ENTRY_COLUMNS}
        entry.update(content_key=f"qh:{i:032d}", folder_id="f_1", rel_path=f"{i}.mp3", size=1, mtime_ns=1, ino=str(i))
        entry.update(spec)
        entry["sort_title"] = entry["title"].casefold()
        index._upsert(entry, None)
        keys[(spec["album"], spec["title"])] = entry["content_key"]
    room = Room([])
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {**index.search(text, limit), "pending_origins": []}), ("done", {})])
    yield room, keys
    room.close()


def _find(page, text):
    page.locator("#findInput").fill(text)
    page.locator("#findInput").press("Enter")


@pytest.mark.parametrize("size", [(1280, 900), (390, 844)], ids=["desktop", "phone"])
def test_an_album_opens_in_track_order_and_queues_whole(house, size):
    room, keys = house
    with chromium() as browser:
        g = Guest(browser, room, "Ann", size)
        g.open("findPanel")
        page = g.page
        _find(page, "abba")
        albums = page.locator('ul.find-list[aria-label="Albums"] > li')
        expect(albums).to_have_count(2, timeout=10000)            # Arrival and Gold: no album view yet
        assert page.get_by_role("button", name="Add album Arrival to Up Next").count() == 0
        albums.filter(has_text="Arrival").get_by_role("button", name="Show songs for Arrival").click()
        rows = page.locator('ul.find-list[aria-label="Album Arrival"] > li')
        expect(rows.locator("strong")).to_have_text(
            ["01 · When I Kissed the Teacher", "02 · Dancing Queen", "09 · Tiger", "Bonus Demo"], timeout=10000)
        expect(page.get_by_role("heading", name="Album: Arrival by ABBA")).to_be_visible()
        expect(page.locator(".season-head .muted")).to_have_text("4 songs")
        assert page.locator('ul.find-list[aria-label="Albums"]').count() == 0     # no redundant album row
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        button = page.get_by_role("button", name="Add album Arrival to Up Next")
        assert button.bounding_box()["height"] >= 44
        button.click()
        wait_until(lambda: len(room.app.added) == 4, "album queued", timeout=20.0, pump=page)
        assert room.app.added == [keys[("Arrival", t)] for t in
                                  ("When I Kissed the Teacher", "Dancing Queen", "Tiger", "Bonus Demo")]
        expect(page.locator(".season-head + p.field-hint")).to_have_text("Added 4 songs to Up Next.", timeout=8000)
        g.assert_clean()


def test_a_two_disc_album_numbers_its_discs(house):
    room, _keys = house
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("findPanel")
        page = g.page
        _find(page, 'album:"The Wall"')
        rows = page.locator('ul.find-list[aria-label="Album The Wall"] > li')
        expect(rows.locator("strong")).to_have_text(["1-01 · In the Flesh?", "2-02 · Hey You"], timeout=10000)
        expect(page.get_by_role("heading", name="Album: The Wall by Pink Floyd")).to_be_visible()
        g.assert_clean()
