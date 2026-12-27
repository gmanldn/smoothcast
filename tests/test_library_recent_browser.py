"""Recently added on the empty Find page, in real headless Chromium (#9329).

Loopback room harness, no receiver. Run with ``SMOOTHCAST_BROWSER_SMOKE=1``.
"""
from __future__ import annotations

import time

import pytest

expect = pytest.importorskip("playwright.sync_api").expect

import browser_journeys
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, RoomHost, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

HERE = [{"origin": "local", "online": True}]


def item(n, title, days, **extra):
    base = {"id": f"qh:{n:032d}", "title": title, "kind": "video", "year": None, "artist": None, "album": None,
            "duration": 2640, "show": None, "season": None, "episode": None, "copies": HERE,
            "added": int(time.time() - days * 86400)}
    return {**base, **extra}


RECENT = [
    item(1, "Low Tide", 0.1, show="The Long Night", season=1, episode=3),
    item(2, "New Film", 1.2, year=2026),
    item(3, "Song", 9.5, kind="music", artist="ABBA", album="Arrival", duration=231),
]


class Library:
    def __init__(self, items):
        self.items, self.calls = items, 0

    def recent(self):
        self.calls += 1
        return {"days": 30, "items": self.items}

    def libraries(self):
        return {"origins": []}


class QueueHost(RoomHost):
    def __init__(self, paths):
        super().__init__(paths)
        self.added: list[str] = []

    def dispatch(self, action, payload):
        if action == "queue_add_key":
            with self._lock:
                self.added.append(payload["key"])
                self._changed()
                return {"message": "Added to the queue."}
        return super().dispatch(action, payload)


@pytest.fixture
def room(monkeypatch):
    monkeypatch.setattr(browser_journeys, "RoomHost", QueueHost)
    r = Room([])
    yield r
    r.close()


@pytest.mark.parametrize("size", [(1280, 900), (390, 844)], ids=["desktop", "phone"])
def test_empty_find_page_lists_recent_media_with_working_rows(room, size):
    room.server.library_browser = library = Library(RECENT)
    with chromium() as browser:
        g = Guest(browser, room, "Ann", size)
        g.open("findPanel")
        page = g.page
        rows = page.locator("#findRecentList > li")
        expect(rows).to_have_count(3, timeout=10000)
        expect(page.get_by_role("heading", name="Recently added")).to_be_visible()
        expect(rows.locator("strong")).to_have_text(["The Long Night · S01E03 · Low Tide", "New Film", "Song"])
        expect(rows.nth(0)).to_contain_text("added today")
        expect(rows.nth(1)).to_contain_text("added yesterday")
        expect(rows.nth(2)).to_contain_text("added 9 days ago")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        # Both navigation links and dynamically rendered media commands must
        # inherit the same paint as the canonical primary action, not just a blue fill.
        controls = page.locator("#findEmpty .quick-links :is(a,button), #findRecentList .queue-actions button")
        expect(controls).to_have_count(10)
        assert controls.evaluate_all("""elements => {
            const ref = getComputedStyle(document.getElementById("findPlaylistOpen"));
            const keys = ["backgroundImage", "color", "borderTopColor",
                          "borderTopWidth", "boxShadow", "fontWeight", "borderTopLeftRadius"];
            return ref.backgroundImage.includes("linear-gradient") && ref.boxShadow !== "none" &&
                elements.every(el => el.dataset.entryAction === "true" &&
                    keys.every(key => getComputedStyle(el)[key] === ref[key]));
        }""")
        add = rows.nth(1).get_by_role("button", name="Add New Film to Up Next")
        assert add.bounding_box()["height"] >= 44
        add.click()
        wait_until(lambda: room.app.added == [RECENT[1]["id"]], "queued from Recently added", timeout=15.0, pump=page)
        assert library.calls == 1                                  # loaded once, not on every refresh
        page.locator("#findInput").fill("alien")
        expect(page.locator("#findRecent")).to_be_hidden()         # a search replaces the empty page
        page.locator("#findInput").fill("")
        expect(rows).to_have_count(3)
        g.assert_clean()


def test_nothing_recent_shows_no_heading_at_all(room):
    room.server.library_browser = Library([])
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("findPanel")
        page = g.page
        expect(page.locator("#findBrowse")).to_be_visible(timeout=10000)
        wait_until(lambda: room.server.library_browser.calls == 1, "recent asked once", timeout=15.0, pump=page)
        expect(page.locator("#findRecent")).to_be_hidden()
        assert page.get_by_role("heading", name="Recently added").count() == 0
        g.assert_clean()
