"""#9363 Find "More YouTube results" in the production room page; fake search backend only."""
from __future__ import annotations

import base64

import pytest

import link_acquisition as acquisition
import portal_cover_external
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


def _rows(*numbers: range) -> list[dict]:
    return [{"id": f"video{n:06d}", "title": f"Video {n}"} for chunk in numbers for n in chunk]


class Provider:
    kinds = frozenset({"youtube"})
    tools = {"youtube": "fixture"}
    probe = launcher = None

    def __init__(self):
        self.asked = []
        # Page two repeats two first-page videos; its first attempt fails; page three is empty.
        self.fail = True

    def search_available(self) -> bool:
        return True

    def search_youtube(self, value, cancelled, offset=0) -> list[dict]:
        self.asked.append(offset)
        if offset == 10 and self.fail:
            self.fail = False
            raise acquisition.LinkError(502, "YouTube search is unavailable right now.")
        page = acquisition.SearchRows({0: _rows(range(10)), 10: _rows(range(8, 18))}.get(offset, []))
        page.more = offset < 20
        return page


def _room() -> Room:
    room = Room([])
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    return room


def test_more_results_append_without_duplicates_until_exhausted():
    room, provider = _room(), Provider()
    room.server.link_readiness_provider = provider
    try:
        with chromium() as browser:
            from playwright.sync_api import expect
            ann = Guest(browser, room, "Ann", (1280, 800))
            ann.open("findPanel")
            page = ann.page
            page.route("**/api/link-jobs", lambda route: route.fulfill(json={"message": "Accepted"}))
            rows = page.locator("#youtubeResults li")
            more = page.locator("#youtubeMore")
            status = page.locator("#youtubeSearchStatus")
            page.locator("#findInput").fill("song")
            assert more.is_hidden()
            page.locator("#youtubeSearch").click()
            rows.nth(9).wait_for()
            first_add = rows.first.locator("button")
            more.click()
            page.get_by_role("button", name="Retry more YouTube results").wait_for()
            assert rows.count() == 10
            assert "Results already shown are kept" in status.inner_text()
            more.click()
            rows.nth(17).wait_for()
            assert rows.count() == 18
            assert len(set(rows.locator("strong").all_inner_texts())) == 18
            # A row painted before "More" still works.
            first_add.click()
            expect(first_add).to_have_text("Download requested")
            more.click()
            more.wait_for(state="hidden")
            assert rows.count() == 18
            assert "No further results from YouTube" in status.inner_text()
            end = page.locator("#youtubeEnd")
            assert "End of results" in end.inner_text()
            assert end.bounding_box()["y"] > rows.last.bounding_box()["y"]
            assert provider.asked == [0, 10, 10, 20]
            page.locator("#findInput").fill("other")
            assert rows.count() == 0 and more.is_hidden() and page.locator("#youtubeEnd").is_hidden()
            # The one deliberate failed page is the only failure allowed.
            assert not ann.errors and not ann.blocked, (ann.errors, ann.blocked)
            assert len(ann.http_errors) == 1, ann.http_errors
    finally:
        room.close()


def test_an_all_live_batch_keeps_more_until_videos_appear():
    room, provider = _room(), Provider()
    empty = acquisition.SearchRows()
    empty.more = True

    def search(value, cancelled, offset=0):
        provider.asked.append(offset)
        return empty if offset < 20 else _rows(range(3))

    provider.search_youtube = search
    room.server.link_readiness_provider = provider
    try:
        with chromium() as browser:
            from playwright.sync_api import expect
            ann = Guest(browser, room, "Ann", (360, 740))
            ann.open("findPanel")
            page = ann.page
            more = page.locator("#youtubeMore")
            status = page.locator("#youtubeSearchStatus")
            page.locator("#findInput").fill("radio")
            page.locator("#youtubeSearch").click()
            expect(status).to_contain_text("live and upcoming streams are left out")
            expect(more).to_be_visible()
            more.click()
            expect(more).to_have_text("More YouTube results")
            expect(more).to_be_enabled()
            more.click()
            expect(page.locator("#youtubeResults li")).to_have_count(3)
            assert provider.asked == [0, 10, 20]
            # An all-live batch followed by the end of the ranking leaves no stuck button.
            provider.search_youtube = lambda value, cancelled, offset=0: [] if offset else empty
            page.locator("#findInput").fill("ended")
            page.locator("#youtubeSearch").click()
            expect(more).to_be_visible()
            more.click()
            expect(status).to_have_text("No YouTube videos found.")
            expect(more).to_be_hidden()
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("size", [(360, 740), (1280, 800)])
def test_video_rows_stay_one_compact_line_on_phone_and_desktop(size, monkeypatch):
    room, provider = _room(), Provider()
    provider.launcher, provider.archive_curl = "fixture", "fixture"
    pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    monkeypatch.setattr(portal_cover_external, "fetch_external",
                        lambda *_a: portal_cover_external.Art(pixel, "image/png"))
    provider.search_youtube = lambda value, cancelled, offset=0: [
        {"id": f"video{n:06d}", "title": "A very long video title " * 6,
         "channel": "A very long channel name " * 4, "duration": 200} for n in range(10)]
    room.server.link_readiness_provider = provider
    try:
        with chromium() as browser:
            from playwright.sync_api import expect
            guest = Guest(browser, room, "Ann", size)
            guest.open("findPanel")
            page = guest.page
            page.locator("#findInput").fill("song")
            page.locator("#youtubeSearch").click()
            row = page.locator("#youtubeResults li").first
            row.wait_for()
            images = page.locator("#youtubeResults .yt-thumb")
            expect(images).to_have_count(10)
            for index in range(10):  # loaded one after another through the room's artwork route
                expect(images.nth(index)).to_have_js_property("naturalWidth", 1)
            thumb = row.locator(".yt-thumb").bounding_box()
            button, box = row.locator("button").bounding_box(), row.bounding_box()
            assert box["height"] <= 90, box
            assert button["width"] >= 44 and button["height"] >= 44, button
            if size[0] <= 520:
                assert box["height"] <= 56, box
            assert thumb["x"] < button["x"] and button["x"] + button["width"] <= box["x"] + box["width"]
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            guest.assert_clean()
    finally:
        room.close()
