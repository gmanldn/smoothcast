"""#6025 cross-pane journey: a Find result is queued, played from the Queue pane, and a peer follows.

Only the shared-library indexer is replaced (one real file inside a shared root, resolved by the
production ``media_source.library_source``); the room page, command fence and Up Next mixin are
the production ones. No receiver, catalogue or real media. Run through
``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pathlib

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

KEY = "qh:" + "a" * 32
TITLE = "Cross Pane Song"


class OneFileIndexer:
    def __init__(self, root: pathlib.Path, path: pathlib.Path) -> None:
        self.root, self.path = root, path

    def entry(self, key):
        return {"folder_id": "f_1"} if key == KEY else None

    def resolve_path(self, key):
        return self.path if key == KEY else None

    def shared_roots(self):
        return [self.root]


def test_find_result_queued_then_played_from_queue_and_a_peer_follows_every_pane():
    room = Room([])
    root = pathlib.Path(room.scratch) / "library"
    root.mkdir()
    song = root / "cross-pane-song.mp3"
    song.write_bytes(b"abc" * 100)
    path = str(song.resolve())
    room.app._library_indexer = OneFileIndexer(root, song.resolve())
    groups = [{"type": "songs", "items": [
        {"id": KEY, "title": TITLE, "artist": "Ann", "copies": [{"origin": "local", "online": True}]}]}]
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": groups, "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ben = Guest(browser, room, "Ben", (1280, 900))
            ben.open("queuePanel")

            # Find -> Add to Up Next: the host queues the file but never starts playback.
            ann.open("findPanel")
            ann.page.locator("#findInput").fill("cross pane")
            ann.page.locator("#findSubmit").click()
            row = ann.page.locator("#findResults li").filter(has_text=TITLE)
            row.wait_for(timeout=8000)
            row.get_by_role("button", name=f"Add {TITLE} to Up Next").click()
            wait_until(lambda: room.app.queue == [path], "the host to queue the Find result", pump=ann.page)
            assert room.app.now_playing is None, "adding from Find must not start playback"
            ben.page.locator("#queue .queue-item").filter(has_text=shown(path)).wait_for(timeout=10000)

            # Queue pane -> Play now: the same item starts on the room receiver.
            ann.open("queuePanel")
            ann.page.get_by_role("button", name=f"Play {shown(path)} now").click()
            wait_until(lambda: room.app.now_playing == path, "playback of the queued Find result", pump=ann.page)
            assert room.app.queue == [path], "playing a queued row must not duplicate it"

            # Ann moves to Home while Ben stays on Queue: both converge on what is playing.
            ann.open("homePanel")
            for guest in (ann, ben):
                guest.page.locator("#state").filter(has_text="Playing").wait_for(state="attached", timeout=8000)
                guest.page.locator("#title").filter(has_text="cross-pane-song.mp3").wait_for(state="attached", timeout=8000)
            ben.page.wait_for_function(
                "() => [...document.querySelectorAll('#queue .queue-item .chip')].some(c => c.textContent === 'Playing now')")
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()
