"""The shared Up Next queue meets #324 in a real headless browser.

Keyboard-only reordering with focus kept and the move announced, every client
converging, impossible moves disabled, a stale move refused and corrected, the
playing item marked (no Play now restart, no Play next), removing it never stops
playback, the empty state, a 320 px phone layout with 44 px controls, and a
1,000-item queue that renders in pages. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

TRACKS = [f"/private/up-next/track{i}.mp3" for i in range(5)]
SHOWN = [shown(path) for path in TRACKS]  # what each untagged row is labelled (#3568)

LAYOUT = r"""() => {
  const shown = el => !!el && !el.hidden && el.offsetParent !== null;
  const panel = document.getElementById('queuePanel');
  const controls = [...panel.querySelectorAll('#queue button, #queue input, .queue-toolbar button')].filter(shown);
  return {
    sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth
      + panel.scrollWidth - panel.clientWidth,
    small: controls.map(el => [el.getAttribute('aria-label') || el.textContent.trim(),
                                Math.round(el.getBoundingClientRect().width), Math.round(el.getBoundingClientRect().height)])
      .filter(([, w, h]) => w < 44 || h < 44),
    clipped: [...panel.querySelectorAll('#queue button, #queue strong, .queue-toolbar button')].filter(shown)
      .filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.textContent.trim()),
  };
}"""
ROWS = r"""() => [...document.querySelectorAll('#queue .queue-item:not(.pinned)')].map(li => ({
  title: li.querySelector('strong').textContent.trim(),
  chip: li.querySelector('.chip').textContent,
  current: li.getAttribute('aria-current'),
  actions: [...li.querySelectorAll('.queue-actions button')].filter(b => !b.hidden).map(b => b.dataset.queueAction),
}))"""


def _names(room) -> list[str]:
    return [path.rsplit("/", 1)[1] for path in room.app.queue]


def _titles(page) -> list[str]:
    return [row["title"] for row in page.evaluate(ROWS)]


def _feedback(page) -> str:
    return page.evaluate("() => document.getElementById('queueFeedback').textContent")


def _open(guest) -> None:
    guest.open("queuePanel")
    guest.page.locator("#queue .queue-item:not(.pinned)").nth(len(guest.room.app.queue) - 1).wait_for()


def test_keyboard_reorder_keeps_focus_announces_and_every_client_converges():
    room = Room(list(TRACKS))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 800))
            ben = Guest(browser, room, "Ben", (1280, 900))
            for guest in (ann, ben):
                _open(guest)
            layout = ann.page.evaluate(LAYOUT)
            assert layout == {"sideways": 0, "small": [], "clipped": []}, layout
            # Preserve the existing phone transfer-detail layout independently
            # of the new add-media toolbar.
            row = ann.page.locator("#queue .queue-item:not(.pinned)").first
            row.hover()
            facts = row.locator(".queue-facts")
            assert facts.count() == 1
            columns = facts.evaluate("e => getComputedStyle(e).gridTemplateColumns.split(' ').length")
            assert columns == 2

            first = ann.page.get_by_role("button", name=f"Move {SHOWN[0]} earlier in Up Next")
            assert first.is_disabled(), "the first row cannot move earlier"

            later = ann.page.get_by_role("button", name=f"Move {SHOWN[1]} later in Up Next")
            later.focus()
            for expected in (["track0.mp3", "track2.mp3", "track1.mp3"],
                             ["track0.mp3", "track2.mp3", "track3.mp3", "track1.mp3"]):
                ann.page.keyboard.press("Enter")
                wait_until(lambda: _names(room)[:len(expected)] == expected, "the keyboard move", pump=ann.page)
                ann.page.wait_for_function(
                    "(t) => document.getElementById('queueFeedback').textContent.startsWith(t + ' moved to position')", arg=SHOWN[1])
                focused = ann.page.evaluate("() => document.activeElement.getAttribute('aria-label')")
                assert focused == f"Move {SHOWN[1]} later in Up Next", "focus follows the moved item"
            assert _feedback(ann.page) == f"{SHOWN[1]} moved to position 4 of 5 in Up Next."
            for guest in (ann, ben):
                guest.page.wait_for_function(
                    "(want) => [...document.querySelectorAll('#queue .queue-item:not(.pinned) strong')]"
                    ".map(e => e.textContent.trim()).join() === want",
                    arg=",".join(SHOWN[i] for i in (0, 2, 3, 1, 4)))
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_a_move_from_a_stale_view_is_refused_and_the_view_corrects_itself():
    room = Room(list(TRACKS))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            for guest in (ann, ben):
                _open(guest)
            # Ann and Ben edit at the same moment: Ann's move leaves her browser against
            # the order she sees, but reaches the host only after Ben's move landed.
            held = []
            ann.page.route(room.origin + "/api/action", lambda route: held.append(route))
            ann.page.get_by_role("button", name=f"Move {SHOWN[3]} earlier in Up Next").click()
            wait_until(lambda: held, "Ann's move to leave her browser", pump=ann.page)
            ben.page.get_by_role("button", name=f"Move {SHOWN[0]} later in Up Next").click()
            wait_until(lambda: _names(room)[:2] == ["track1.mp3", "track0.mp3"], "Ben's move", pump=ben.page)
            held[0].continue_()
            ann.page.unroute(room.origin + "/api/action")

            wait_until(lambda: "Up Next changed" in _feedback(ann.page), "the refusal to be shown",
                       pump=ann.page)
            assert _names(room) == ["track1.mp3", "track0.mp3", "track2.mp3", "track3.mp3", "track4.mp3"], \
                "a move against an old order is not applied"
            ann.page.wait_for_function(
                "(t) => document.querySelector('#queue .queue-item:not(.pinned) strong').textContent.trim() === t",
                arg=SHOWN[1],
                timeout=15000)
            assert _titles(ann.page) == [shown(n) for n in _names(room)], "Ann's view converges on the host order"
            assert ann.http_errors == ["POST /api/action -> 409"]
            ann.http_errors.clear()
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_the_playing_item_is_marked_never_restarted_and_removing_it_keeps_playback():
    room = Room(list(TRACKS[:4]))
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 800))
            _open(ann)
            ann.page.get_by_role("button", name=f"Play {SHOWN[1]} now").click()
            wait_until(lambda: room.app.now_playing == TRACKS[1], "playback to start", pump=ann.page)
            room.app.position = 300.0
            ann.page.wait_for_function(
                "() => [...document.querySelectorAll('#queue .queue-item .chip')].some(c => c.textContent === 'Playing now')")
            rows = {row["title"]: row for row in ann.page.evaluate(ROWS)}
            assert rows[SHOWN[1]]["chip"] == "Playing now" and rows[SHOWN[1]]["current"] == "true"
            assert "play" not in rows[SHOWN[1]]["actions"], "Play now would restart the playing item"
            assert "next" not in rows[SHOWN[1]]["actions"]
            assert rows[SHOWN[2]]["chip"] == "Up next", "the item after the playing one plays next"
            assert rows[SHOWN[0]]["chip"] == "Queued" and rows[SHOWN[0]]["current"] == "false"
            assert ann.page.get_by_role("button", name=f"Play {SHOWN[2]} next").is_disabled(), "already next"

            ann.page.get_by_role("button", name=f"Remove {SHOWN[1]} from Up Next").click()
            wait_until(lambda: TRACKS[1] not in room.app.queue, "the removal", pump=ann.page)
            assert room.app.now_playing == TRACKS[1] and room.app.position == 300.0, \
                "removing the playing item from Up Next never stops or restarts it"
            ann.page.wait_for_function(
                "() => ![...document.querySelectorAll('#queue .queue-item .chip')].some(c => c.textContent === 'Playing now')")
            assert [row["chip"] for row in ann.page.evaluate(ROWS)][0] == "Up next"
            ann.assert_clean()
    finally:
        room.close()


def test_empty_up_next_explains_itself_and_disables_bulk_actions():
    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 800))
            ann.open("queuePanel")
            empty = ann.page.locator("#queue .empty")
            empty.wait_for()
            # The unified transfer workspace reworded the empty state (#4405).
            assert "Queue is empty. Add media above." in empty.text_content()
            # The five routes stay ahead of the queue and usable at every width.
            for width in (320, 768, 1280):
                ann.page.set_viewport_size({"width": width, "height": 900})
                layout = ann.page.evaluate("""() => {
                  const toolbar = document.querySelector('#queueAddToolbar');
                  const queue = document.querySelector('#queue');
                  const links = [...toolbar.querySelectorAll('a')].filter(a => !a.hidden);
                  return {
                    above: toolbar.getBoundingClientRect().bottom <= queue.getBoundingClientRect().top,
                    workspaceAbove: document.querySelector('#queueContribution').getBoundingClientRect().bottom <= queue.getBoundingClientRect().top,
                    helpClosed: !document.querySelector('#queueHelp').open && !document.querySelector('#queueTransferDiagnostics').open && !document.querySelector('#linkAcquisition').open,
                    pickerUsable: document.querySelector('#videoFile').getBoundingClientRect().height >= 44 && document.querySelector('#uploadButton').getBoundingClientRect().height >= 44,
                    usable: links.every(a => {
                      const r = a.getBoundingClientRect();
                      return r.height >= 44 && r.left >= 0 && r.right <= innerWidth;
                    }),
                    count: links.length
                  };
                }""")
                assert layout == {"above": True, "workspaceAbove": True, "helpClosed": True,
                                  "pickerUsable": True, "usable": True, "count": 4}, layout
                ann.page.locator("#openUploadEntry").focus()
                assert ann.page.evaluate("() => document.activeElement.id") == "openUploadEntry"
                assert ann.page.evaluate(LAYOUT)["sideways"] == 0
            ann.page.set_viewport_size({"width": 320, "height": 800})
            enabled = ann.page.evaluate(
                "() => [...document.querySelectorAll('.queue-toolbar button')].filter(b => !b.disabled).map(b => b.id)")
            assert enabled == []
            assert ann.page.evaluate(LAYOUT)["sideways"] == 0
            ann.assert_clean()
    finally:
        room.close()


def test_a_thousand_item_queue_renders_in_pages_and_edits_stay_quick():
    room = Room([f"/private/up-next/song{i:04d}.mp3" for i in range(1000)])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            first_row = ann.page.locator("#queue .queue-item:not(.pinned)").first
            ann.open("queuePanel")
            first_row.wait_for()
            rows = ann.page.locator("#queue .queue-item:not(.pinned)")
            assert rows.count() == 100, "only the first page is in the DOM"
            assert ann.page.locator("#queueCount").text_content() == "100 of 1000 shown"
            ann.page.get_by_role("button", name="Show 100 more of 900 remaining").click()
            ann.page.wait_for_function(
                "() => document.querySelectorAll('#queue .queue-item:not(.pinned)').length === 200")
            started = ann.page.evaluate("() => performance.now()")
            ann.page.get_by_role("button", name=f"Move {shown('/private/up-next/song0000.mp3')} later in Up Next").click()
            ann.page.wait_for_function(
                "(t) => document.querySelector('#queue .queue-item:not(.pinned) strong').textContent.trim() === t",
                arg=shown("/private/up-next/song0001.mp3"))
            elapsed = ann.page.evaluate("() => performance.now()") - started
            assert elapsed < 3000, f"a move in a 1,000-item queue took {elapsed:.0f} ms"
            assert rows.count() == 200, "an edit keeps the pages already shown"
            ann.assert_clean()
    finally:
        room.close()
