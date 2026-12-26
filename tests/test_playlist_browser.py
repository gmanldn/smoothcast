"""Opening a playlist file in the real room page (#8199). Real headless Chromium, real matcher.

Loopback room harness, a fixture library on disk, no receiver. Run with ``SMOOTHCAST_BROWSER_SMOKE=1``.
"""
from __future__ import annotations

import pytest

expect = pytest.importorskip("playwright.sync_api").expect

import browser_journeys
import library_folders as lf
import library_index_v2 as li
import mesh_library
import replica_store as rs
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, RoomHost, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

FILES = ["ABBA/Arrival/01 Dancing Queen.mp3", "ABBA/Arrival/02 Fernando.mp3",
         "Queen/Bohemian Rhapsody.mp3", "Films/Alien (1979).mkv"]
M3U = ("#EXTM3U\n#EXTINF:354,Queen - Bohemian Rhapsody\nD:\\Music\\Queen\\Bohemian Rhapsody.mp3\n"
       "/home/ann/Music/ABBA/Arrival/02 Fernando.mp3\nGone Forever.mp3\nhttps://radio.example.invalid/live.mp3\n"
       "ABBA/Arrival/01 Dancing Queen.mp3\n")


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
def house(monkeypatch, tmp_path):
    monkeypatch.setattr(browser_journeys, "RoomHost", QueueHost)
    media = tmp_path / "Media"
    for rel in FILES:
        target = media / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(rel.encode() * 20)
    index = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
    index.set_folders([lf.LibraryFolder("f_1", str(media), "Media", "auto", True)])
    index.scan_all()
    library = mesh_library.MeshLibrary(index, store=rs.ReplicaStore(tmp_path / "r.sqlite3"))
    keys = {rel: key for key, rel in index._conn.execute("SELECT content_key, rel_path FROM entries")}
    room = Room([])
    room.server.library_browser = library
    yield room, keys
    room.close()


def _choose(page, name, text):
    page.locator("#findPlaylistFile").set_input_files(
        {"name": name, "mimeType": "audio/x-mpegurl", "buffer": text.encode("utf-8")})


@pytest.mark.parametrize("size", [(1280, 900), (390, 844)], ids=["desktop", "phone"])
def test_a_playlist_lists_what_it_found_in_order_and_queues_it_all(house, size):
    room, keys = house
    with chromium() as browser:
        g = Guest(browser, room, "Ann", size)
        g.open("findPanel")
        page = g.page
        opener = page.get_by_role("button", name="Open a playlist file")
        expect(opener).to_be_visible(timeout=10000)
        assert opener.bounding_box()["height"] >= 44
        _choose(page, "road trip.m3u", M3U)
        rows = page.locator('ul.find-list[aria-label="Playlist road trip.m3u"] > li')
        expect(rows).to_have_count(3, timeout=10000)
        expect(page.get_by_role("heading", name="Playlist: road trip.m3u")).to_be_visible()
        expect(page.locator(".season-head .muted")).to_have_text("3 of 5 found in the shared library.")
        expect(rows.locator("strong")).to_have_text(["Bohemian Rhapsody", "02 Fernando", "01 Dancing Queen"])
        left = page.locator("details", has_text="Left out (2)")
        left.locator("summary").click()
        expect(left.locator("li")).to_have_text([
            "live.mp3: an internet address; paste it as a link instead",
            "Gone Forever.mp3: not in a shared library"])
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.get_by_role("button", name="Add playlist road trip.m3u to Up Next").click()
        wait_until(lambda: len(room.app.added) == 3, "playlist queued", timeout=20.0, pump=page)
        assert room.app.added == [keys["Queen/Bohemian Rhapsody.mp3"], keys["ABBA/Arrival/02 Fernando.mp3"],
                                  keys["ABBA/Arrival/01 Dancing Queen.mp3"]]
        expect(page.locator(".season-head + p.field-hint")).to_have_text("Added 3 items to Up Next.", timeout=8000)
        g.assert_clean()


def test_wrong_files_and_empty_matches_say_so_plainly(house):
    room, _keys = house
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("findPanel")
        page = g.page
        expect(page.get_by_role("button", name="Open a playlist file")).to_be_visible(timeout=10000)
        status = page.locator("#findStatus")
        _choose(page, "holiday.txt", "just some notes\n")
        expect(status).to_have_text("That file is not an M3U, PLS or XSPF playlist.", timeout=8000)
        _choose(page, "huge.m3u", "#EXTM3U\n" + "x.mp3\n" * 60000)
        expect(status).to_have_text("That playlist is too large. The limit is 256 KB.", timeout=8000)
        _choose(page, "other house.m3u", "#EXTM3U\nNot Here.mp3\n")
        expect(status).to_have_text("Nothing in other house.m3u matches a file in the shared library.", timeout=8000)
        expect(page.get_by_role("button", name="Add playlist other house.m3u to Up Next")).to_be_disabled()
        assert room.app.added == []
        expect(page.get_by_role("button", name="Open a playlist file")).to_be_hidden()     # the playlist took its place
        page.get_by_role("button", name="Close playlist").click()
        expect(page.get_by_role("button", name="Open a playlist file")).to_be_focused()
        assert page.locator('ul.find-list[aria-label^="Playlist "]').count() == 0
        _choose(page, "again.m3u", M3U)                              # the same control works again afterwards
        expect(page.locator('ul.find-list[aria-label="Playlist again.m3u"] > li')).to_have_count(3, timeout=10000)
