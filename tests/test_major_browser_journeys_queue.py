"""The shared Up Next queue meets #324 in a real headless browser.

Keyboard-only reordering with focus kept and the move announced, every client
converging, impossible moves disabled, a stale move refused and corrected, the
playing item marked (no Play now restart, no Play next), removing it never stops
playback, the empty state, a 320 px phone layout with 44 px controls, and a
1,000-item queue that renders in pages. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pathlib
from types import SimpleNamespace
from unittest import mock

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, edit_is_quick, shown, wait_until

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


ROW_CONTROLS = r"""() => {
  const panel = document.getElementById('queuePanel').getBoundingClientRect();
  return [...document.querySelectorAll('#queue .queue-item:not(.pinned)')].map(li => ({
    title: li.querySelector('strong').textContent.trim(),
    controls: [...li.querySelectorAll('.queue-actions button')].map(b => {
      const box = b.getBoundingClientRect(), css = getComputedStyle(b);
      return {action: b.dataset.queueAction, label: b.getAttribute('aria-label'),
              shown: !b.hidden && css.display !== 'none' && css.visibility === 'visible' && css.opacity !== '0'
                     && box.width > 0 && box.height > 0,
              inside: box.left >= panel.left - 1 && box.right <= panel.right + 1};
    }),
  }));
}"""


def test_every_queue_row_keeps_its_vote_play_move_and_remove_controls_at_every_width():
    """Remove and the other row controls must never vanish or spill out of a queue row (regression guard)."""
    room = Room(list(TRACKS))
    try:
        with chromium() as browser:
            for width in (320, 480, 640, 900, 1280, 1920):
                guest = Guest(browser, room, "Ann", (width, 900))
                _open(guest)
                rows = guest.page.evaluate(ROW_CONTROLS)
                assert len(rows) == len(TRACKS), (width, rows)
                for row in rows:
                    actions = [c["action"] for c in row["controls"]]
                    assert actions == ["vote", "play", "move-earlier", "move-later", "next", "remove"], (width, row)
                    for control in row["controls"]:
                        assert control["shown"] and control["inside"], (width, row["title"], control)
                        assert control["label"], (width, row["title"], control)
                    remove = next(c for c in row["controls"] if c["action"] == "remove")
                    assert remove["label"] == f"Remove {row['title']} from Up Next", (width, remove)
                guest.assert_clean()
                guest.context.close()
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
    from playwright.sync_api import expect

    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 800))
            ann.open("queuePanel")
            empty = ann.page.locator("#queue .empty")
            empty.wait_for()
            # The unified transfer workspace reworded the empty state (#4405).
            assert "Queue is empty. Add media above." in empty.text_content()
            # The three toolbar routes stay ahead of the queue and usable at every width.
            for width in (320, 768, 1280):
                ann.page.set_viewport_size({"width": width, "height": 900})
                layout = ann.page.evaluate("""() => {
                  const toolbar = document.querySelector('#queueAddToolbar');
                  const queue = document.querySelector('#queue');
                  const links = [...toolbar.querySelectorAll('.queue-add-links > :is(a,button)')].filter(a => !a.hidden);
                  const help = toolbar.querySelector('.queue-add-links > #queueHelp');
                  const summary = help?.querySelector('summary');
                  return {
                    above: toolbar.getBoundingClientRect().bottom <= queue.getBoundingClientRect().top,
                    workspaceAbove: document.querySelector('#queueContribution').getBoundingClientRect().bottom <= queue.getBoundingClientRect().top,
                    framed: getComputedStyle(queue).borderTopWidth === '2px' &&
                      getComputedStyle(queue).borderTopColor === (() => {   // the --info token, as painted
                        const probe = document.createElement('span'); probe.style.color = 'var(--info)';
                        document.body.append(probe); const c = getComputedStyle(probe).color; probe.remove(); return c; })(),
                    helpClosed: !document.querySelector('#queueHelp').open && !document.querySelector('#queueTransferDiagnostics').open,
                    helpCompact: !!summary && summary.getBoundingClientRect().height >= 44 &&
                      summary.getBoundingClientRect().width <= 100 && summary.getBoundingClientRect().right <= innerWidth &&
                      help.getBoundingClientRect().height <= 48,
                    // Closed <details> descendants can retain layout boxes without being visible.
                    idleReviewHidden: ['videoFile','uploadQueue','uploadButton','uploadSelectionSummary','musicFolderPick'].every(id=>!document.getElementById(id).checkVisibility({visibilityProperty:true})),
                    headingCompact: (() => {   // visible pane title that leads the pane, above the add toolbar
                      const heading = document.querySelector('#queueHeading');
                      const rect = heading.getBoundingClientRect();
                      return heading.classList.contains('pane-title') &&
                        getComputedStyle(heading).visibility === 'visible' &&
                        rect.width > 40 && rect.height > 14 &&
                        rect.bottom <= toolbar.getBoundingClientRect().top + 1;
                    })(),
                    countInToolbar: toolbar.contains(document.querySelector('#queueCount')),
                    usable: links.every(a => {
                      const r = a.getBoundingClientRect();
                      return r.height >= 44 && r.left >= 0 && r.right <= innerWidth;
                    }),
                    ids: links.map(a => a.id)
                  };
                }""")
                # Loopback has the local-host share route; do not hard-code a guest count.
                assert layout == {"above": True, "workspaceAbove": True, "framed": True, "helpClosed": True,
                                  "helpCompact": True, "idleReviewHidden": True, "headingCompact": True, "countInToolbar": True,
                                  "usable": True, "ids": [
                                      "openUploadEntry", "openFindEntry", "queueShareFolder"]}, layout
                opener = ann.page.locator("#openUploadEntry")
                dialog = ann.page.locator("#queueAddDialog")
                expect(dialog).to_be_hidden()
                expect(ann.page.locator("#queueAddNext")).to_be_hidden()
                expect(ann.page.locator("#openLinkAcquisition")).to_be_hidden()
                opener.press("Enter")
                expect(dialog).to_be_visible()
                expect(dialog).to_have_accessible_name("Add To Queue")
                expect(dialog).to_contain_text("Add to Up Next keeps current playback uninterrupted")
                expect(dialog).to_contain_text("magnet link")
                assert dialog.evaluate("el => el.matches(':modal') && el.scrollWidth <= el.clientWidth + 1")
                for choice in ("queueAddNext", "openLinkAcquisition", "queueAddCancel"):
                    target = ann.page.locator("#" + choice)
                    expect(target).to_be_visible()
                    assert target.bounding_box()["height"] >= 44
                ann.page.keyboard.press("Escape")
                expect(dialog).to_be_hidden()
                expect(opener).to_be_focused()
                opener.click()
                ann.page.locator("#queueAddCancel").click()
                expect(dialog).to_be_hidden()
                expect(opener).to_be_focused()
                # A browser history/hash navigation must not leave a top-layer blocker.
                opener.click()
                ann.page.evaluate("location.hash = '#findPanel'")
                expect(dialog).to_be_hidden()
                ann.open("queuePanel")
                expect(opener).to_be_visible()
                # Static heading retains semantic focus; the keyboard focus ring is drawn on
                # the queue it labels (#6850), never on the heading itself.
                ann.page.keyboard.press("Tab")
                ann.page.locator("#queueHeading").focus()
                expect(ann.page.locator("#queueHeading")).to_be_focused()
                assert ann.page.locator("#queue").evaluate("(el) => getComputedStyle(el).outlineStyle") == "solid"
                assert ann.page.locator("#queueHeading").evaluate(
                    "(el) => getComputedStyle(el).outlineStyle") == "none"
                # Positive and negative visibility controls: the music-folder route
                # must be reachable by keyboard, then disappear again on closure.
                folder = ann.page.locator("#musicFolderPick")
                help_summary = ann.page.locator("#queueHelp > summary")
                expect(folder).to_be_hidden()
                help_summary.press("Enter")
                expect(folder).to_be_visible()
                help_summary.press("Enter")
                expect(folder).to_be_hidden()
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


def _timed_move_later(page, moved: str, expected_first: str) -> float:
    """Milliseconds from clicking "later" on ``moved`` until ``expected_first`` leads the queue."""
    started = page.evaluate("() => performance.now()")
    page.get_by_role("button", name=f"Move {shown(f'/private/up-next/{moved}.mp3')} later in Up Next").click()
    page.wait_for_function(
        "(t) => document.querySelector('#queue .queue-item:not(.pinned) strong').textContent.trim() === t",
        arg=shown(f"/private/up-next/{expected_first}.mp3"))
    return page.evaluate("() => performance.now()") - started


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
            # The same move on a five-item queue, measured the same way just before: it says how
            # fast this host is right now, so a scheduler hiccup is not mistaken for list size.
            small_room = Room([f"/private/up-next/small{i}.mp3" for i in range(5)])
            try:
                small = Guest(browser, small_room, "Bea", (1280, 900))
                small.open("queuePanel")
                small.page.locator("#queue .queue-item:not(.pinned)").first.wait_for()
                baseline = _timed_move_later(small.page, "small0", "small1")
                small.assert_clean()
            finally:
                small_room.close()
            elapsed = _timed_move_later(ann.page, "song0000", "song0001")
            assert edit_is_quick(elapsed, baseline), (
                f"a move in a 1,000-item queue took {elapsed:.0f} ms (five-item baseline {baseline:.0f} ms)")
            assert rows.count() == 200, "an edit keeps the pages already shown"
            ann.assert_clean()
    finally:
        room.close()


def test_compact_queue_contribution_preserves_review_and_navigation():
    """The new workspace is actionable, not a second upload or playback surface."""
    from playwright.sync_api import expect

    room = Room(list(TRACKS))
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Contribution review", (320, 800))
            page = guest.page
            reservations = []
            page.on("request", lambda req: reservations.append(req.url)
                    if (req.method == "POST" and req.url == room.origin + "/api/uploads")
                    or (req.method == "PUT" and "/api/uploads/" in req.url) else None)
            guest.open("queuePanel")
            expect(page.locator("#uploadButton")).to_be_disabled()
            expect(page.locator("#videoFile")).to_be_hidden()
            expect(page.locator("#uploadQueue")).to_be_hidden()
            expect(page.locator("#musicFolderPick")).to_be_hidden()
            original = list(room.app.queue)
            # Entry opens only the explanatory modal. The explicit choice opens the native chooser.
            page.locator("#openUploadEntry").press("Enter")
            expect(page.locator("#queueAddDialog")).to_be_visible()
            assert not reservations
            with page.expect_file_chooser() as chosen:
                page.locator("#queueAddNext").press("Enter")
            expect(page.locator("#queueAddDialog")).to_be_hidden()
            chosen.value.set_files({"name": "review.mp4", "mimeType": "video/mp4",
                                    "buffer": b"review only"})
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("review.mp4")
            expect(page.locator("#uploadSelectionSummary")).to_be_visible()
            expect(page.locator("#uploadButton")).to_be_enabled()
            expect(page.locator("#uploadButton")).to_be_visible()
            expect(page.locator("#uploadQueue")).to_be_checked()
            page.locator("#uploadQueue").uncheck()
            expect(page.locator("#uploadButton")).to_have_text("Upload and cast")
            # Queue entry returns to the safe default without discarding the file.
            page.locator("#openUploadEntry").click()
            page.locator("#queueAddNext").click()
            expect(page.locator("#queueAddDialog")).to_be_hidden()
            expect(page.locator("#uploadQueue")).to_be_checked()
            expect(page.locator("#uploadButton")).to_have_text("Upload and add")
            guest.open("mediaPanel")
            expect(page.locator("#uploadCard")).to_be_hidden()
            guest.open("queuePanel")
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("review.mp4")
            expect(page.locator("#uploadButton")).to_be_enabled()
            # Help is keyboard accessible; the monitor is internal and rows own diagnostics.
            expect(page.locator("#queueTransferDiagnostics")).to_be_hidden()
            expect(page.locator("#linkJobPanel")).to_have_count(0)
            for ident, child in (("queueHelp", ".help-body"),):
                detail = page.locator("#" + ident)
                assert not detail.evaluate("el => el.open")
                summary = detail.locator("summary").first
                summary.press("Enter")
                expect(detail.locator(child)).to_be_visible()
                assert detail.evaluate("el => el.open")
                summary.press("Enter")
                expect(detail.locator(child)).to_be_hidden()
            page.locator("#openUploadEntry").click()
            page.locator("#openLinkAcquisition").click()
            expect(page.locator("#queueAddDialog")).to_be_hidden()
            expect(page.locator("#linkInput")).to_be_visible()
            page.locator("#linkInput").fill("https://youtu.be/dQw4w9WgXcQ")
            expect(page.locator("#linkAuthorised")).to_have_count(0)
            expect(page.locator("#linkSubmit")).to_be_disabled()
            expect(page.locator("#openLinkAcquisition")).to_have_attribute("aria-expanded", "true")
            # Pre-submit status lives in #linkAvailability; #linkFeedback only speaks after a submit (#7513).
            expect(page.locator("#linkAvailability")).to_contain_text("unavailable in this room")
            # A drop replaces the unsubmitted selection and forces queue intent.
            page.evaluate("""() => {
                const data = new DataTransfer();
                data.items.add(new File(["review"], "song.mp3", {type:"audio/mpeg"}));
                document.getElementById("queuePanel").dispatchEvent(
                    new DragEvent("drop", {dataTransfer:data,bubbles:true,cancelable:true}));
            }""")
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("song.mp3")
            expect(page.locator("#uploadQueue")).to_be_checked()
            expect(page.locator("#uploadQueue")).to_be_disabled()
            expect(page.locator("#uploadButton")).to_be_enabled()
            # Invalid selections cannot partially start a batch.
            page.locator("#videoFile").set_input_files([
                {"name": "valid.mp4", "mimeType": "video/mp4", "buffer": b"valid"},
                {"name": "invalid.txt", "mimeType": "text/plain", "buffer": b"invalid"},
            ])
            expect(page.locator("#uploadButton")).to_be_disabled()
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("invalid.txt")
            assert room.app.queue == original
            assert not reservations, reservations
            assert "cast_upload" not in room.app.actions
            assert "queue_add" not in room.app.actions
            guest.assert_clean()
    finally:
        room.close()


def test_compact_queue_contribution_expanded_controls_remain_in_view():
    """Bound the entire workspace, including expanded help, at phone to desktop widths."""
    from playwright.sync_api import expect

    room = Room(list(TRACKS))
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Responsive review", (320, 800))
            page = guest.page
            guest.open("queuePanel")
            assert page.locator("#linkAcquisition").is_hidden()
            page.locator("#openUploadEntry").click()
            page.locator("#openLinkAcquisition").click()
            expect(page.locator("#queueAddDialog")).to_be_hidden()
            assert page.locator("#linkInput").is_visible()
            page.locator("#videoFile").set_input_files({
                "name": "a-very-long-media-name-" * 8 + ".mp4",
                "mimeType": "video/mp4", "buffer": b"review",
            })
            for width in (320, 390, 640, 768, 1280, 1920):
                page.set_viewport_size({"width": width, "height": 900})
                layout = page.evaluate("""() => {
                        const root=document.querySelector('#queueContribution');
                        const shown=e=>e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
                        const controls=[...root.querySelectorAll('button, input:not([type=checkbox]), summary')].filter(shown);
                        const box=root.getBoundingClientRect();
                        return {
                            overflow:document.documentElement.scrollWidth > innerWidth,
                            workspaceOverflow:root.scrollWidth > root.clientWidth+1,
                            outside:controls.filter(e=>{const r=e.getBoundingClientRect();
                                return r.left < box.left-1 || r.right > box.right+1}).map(e=>e.id||e.textContent),
                            short:controls.filter(e=>e.getBoundingClientRect().height<44-1).map(e=>e.id||e.textContent),
                            before:box.bottom<=document.querySelector('#queue').getBoundingClientRect().top,
                        };
                    }""")
                assert layout == {"overflow": False, "workspaceOverflow": False,
                                  "outside": [], "short": [], "before": True}, (width, layout)
            page.set_viewport_size({"width": 320, "height": 800})
            page.add_style_tag(content="html{font-size:200% !important}")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            guest.assert_clean()
    finally:
        room.close()


def test_a_queue_upload_reserves_host_storage_with_exactly_one_request():
    """One chosen file is one reservation POST; a repeat is a second host reservation (#4405)."""
    room = Room(TRACKS[:1])
    audio = SimpleNamespace(has_video=False, audio_streams=[object()], is_audio_only=True, duration=1.0)
    song = pathlib.Path(room.scratch) / "single-reservation.mp3"
    song.write_bytes(b"abcdef" * 100)
    try:
        with chromium() as browser, mock.patch("streamer.ffprobe", return_value=audio):
            guest = Guest(browser, room, "Reservation", (1280, 900))
            page = guest.page
            reservations = []
            page.on("request", lambda req: reservations.append(req.url)
                    if req.method == "POST" and req.url == room.origin + "/api/uploads" else None)
            guest.open("queuePanel")
            page.locator("#videoFile").set_input_files(str(song))
            upload = page.locator("#uploadButton")
            wait_until(upload.is_enabled, "Upload and add to enable", pump=page)
            upload.click()
            wait_until(lambda: len(room.app.queue) == 2,
                       "the host to receive the upload in Up Next", timeout=20.0, pump=page)
            assert len(reservations) == 1, reservations
            guest.assert_clean()
    finally:
        room.close()


IDLE_REVIEW_HIDDEN = r"""() => ['videoFile','uploadQueue','uploadButton','uploadSelectionSummary','musicFolderPick']
  .every(id => !document.getElementById(id).checkVisibility({visibilityProperty: true}))"""


def test_the_idle_review_oracle_detects_a_visible_open_help_and_an_active_review():
    """Negative controls for the ``idleReviewHidden`` oracle (#5246): it must turn False when
    the controls it names are genuinely visible, so a closed-but-laid-out ``<details>`` cannot
    pass it by accident and a regression that always reports hidden cannot go unseen."""
    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 800))
            ann.open("queuePanel")
            page = ann.page
            assert page.evaluate(IDLE_REVIEW_HIDDEN) is True
            summary = page.locator("#queueHelp > summary")
            summary.press("Enter")  # genuinely open Help reveals the music-folder route
            assert page.evaluate(IDLE_REVIEW_HIDDEN) is False
            summary.press("Enter")
            assert page.evaluate(IDLE_REVIEW_HIDDEN) is True
            page.locator("#openUploadEntry").press("Enter")
            with page.expect_file_chooser() as chosen:  # an active review shows its summary and button
                page.locator("#queueAddNext").press("Enter")
            chosen.value.set_files({"name": "review.mp4", "mimeType": "video/mp4", "buffer": b"review"})
            page.locator("#uploadSelectionSummary").wait_for(state="visible")
            assert page.evaluate(IDLE_REVIEW_HIDDEN) is False
            ann.assert_clean()
    finally:
        room.close()


def test_queue_rectangle_fill_uses_lighter_brand_blue():
    room = Room(TRACKS)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("queuePanel")
            ann.page.locator("#queue .queue-item:not(.pinned)").first.wait_for()
            result = ann.page.evaluate("""() => {
              const queue = document.querySelector('#queue');
              const probe = document.createElement('li');
              const failed = document.createElement('li');
              failed.className = 'queue-item pinned incoming';
              failed.dataset.stage = 'failed';
              failed.dataset.expanded = 'true';
              queue.prepend(failed, probe);
              try {
                // #9367: with nothing playing, the first waiting row carries the next-up tint.
                const [nextUp, normal] = queue.querySelectorAll('.queue-item:not(.pinned)');
                const colour = el => getComputedStyle(el).backgroundColor;
                const expected = percent => {
                  probe.style.backgroundColor = 'color-mix(in srgb,var(--info) ' + percent + '%,var(--input))';
                  return colour(probe);
                };
                const expanded = normal.dataset.expanded === 'true';
                return {
                  // #7780: accepted compact rows use 34/38%; pinned failures retain 30%.
                  nextUp: colour(nextUp) === expected(16),
                  normal: colour(normal) === expected(expanded ? 38 : 34),
                  failed: colour(failed) === expected(30),
                  brighter: colour(failed) !== expected(17),
                  distinct: colour(failed) !== colour(queue)
                };
              } finally {
                failed.remove();
                probe.remove();
              }
            }""")
            assert result == {"nextUp": True, "normal": True, "failed": True, "brighter": True, "distinct": True}, result
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1440])
def test_queue_add_dialog_releases_update_recovery_focus_without_losing_selection(width):
    from playwright.sync_api import expect

    room = Room(list(TRACKS))
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Queue update recovery", (width, 900))
            page = guest.page
            guest.open("queuePanel")
            page.locator("#videoFile").set_input_files({
                "name": "retained.mp4", "mimeType": "video/mp4", "buffer": b"review only",
            })
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("retained.mp4")
            original = list(room.app.queue)
            opener = page.locator("#openUploadEntry")
            opener.click()
            expect(page.locator("#queueAddDialog")).to_be_visible()
            page.evaluate("window.scReloadAfterUpdate()")
            expect(page.locator("#queueAddDialog")).to_be_hidden()
            expect(page.locator("#updateNotice")).to_be_hidden()
            expect(page.locator("#updateBtn")).to_be_focused()
            expect(page.locator("#updateBtn")).to_have_attribute("data-page-roll-pending", "1")
            expect(opener).to_be_disabled()
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("retained.mp4")
            assert page.locator("#videoFile").evaluate("el => el.files[0].name") == "retained.mp4"
            assert room.app.queue == original
            assert "cast_upload" not in room.app.actions
            assert "queue_add" not in room.app.actions
            # Exercise the real header click handler, not just the rollover hook.
            # A cancelled confirmation must preserve the selected file and must
            # never fall through to the host's install/check endpoint.
            update_posts = []

            def fence_update(route):
                if route.request.method == "POST":
                    update_posts.append(route.request.url)
                    route.abort()
                else:
                    route.continue_()

            page.route(room.origin + "/api/update", fence_update)
            # The Guest already dismisses any confirmation it was not told to
            # accept and records it; a second dialog handler would dismiss twice.
            seen = len(guest.confirmations)
            page.locator("#updateBtn").click()
            wait_until(lambda: len(guest.confirmations) > seen, "the reload confirmation", pump=page)
            confirmations = guest.confirmations[seen:]
            assert len(confirmations) == 1, confirmations
            assert "discard selected files" in confirmations[0]
            guest.errors.remove(f"unexpected dialog: {confirmations[0]}")
            expect(page.locator("#updateBtn")).to_have_attribute("data-page-roll-pending", "1")
            expect(page.locator("#updateNotice")).to_be_hidden()
            expect(page.locator("#uploadSelectionSummary")).to_contain_text("retained.mp4")
            assert page.locator("#videoFile").evaluate("el => el.files[0].name") == "retained.mp4"
            assert update_posts == [], "page reload must not request a host update"
            assert room.app.queue == original
            assert "cast_upload" not in room.app.actions
            assert "queue_add" not in room.app.actions
            guest.assert_clean()
    finally:
        room.close()
