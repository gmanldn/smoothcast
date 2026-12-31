"""Real-browser Up Next checks at phone width (#324). Opt in: SMOOTHCAST_BROWSER_SMOKE=1."""
from __future__ import annotations

import os
import math
import threading
import time

import pytest

import portal
from test_portal import PortalRig

SETTLED = "() => document.fonts.ready.then(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))))"  # fonts loaded + two frames

OPT_IN = os.environ.get("SMOOTHCAST_BROWSER_SMOKE") == "1"


def test_phone_header_lets_the_version_shrink():
    page = portal._page().decode()
    assert ".brand h1{display:none}.sc-version{flex:0 1 auto;min-width:0;overflow-wrap:anywhere" in page


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_queue_320px_no_overflow_named_buttons_and_keyboard_move():
    from playwright.sync_api import sync_playwright

    queue = [{"id": f"q{i}", "title": f"Track {i} " + "long name " * (4 if i % 7 == 0 else 0),
              "name": f"t{i}.mp3"} for i in range(120)]
    rig = PortalRig(queue=queue)
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        context = browser.new_context(viewport={"width": 320, "height": 640}, service_workers="block")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", lambda route: route.continue_()
                   if route.request.url.startswith(origin + "/") else route.abort())
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Phone")
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            items = page.locator("#queue .queue-item")
            items.nth(99).wait_for()
            assert items.count() == 100
            page.locator("#queue [data-queue-more]").click()
            assert items.count() == 120
            assert page.locator("#queue [data-queue-more]").count() == 0
            assert "120 of 120" in page.locator("#queueFeedback").inner_text()
            width, inner = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
            assert width <= inner, f"page is {width}px wide in a {inner}px viewport"
            unnamed = page.evaluate("""[...document.querySelectorAll('#queue button')].filter(
                b => !(b.getAttribute('aria-label') || b.textContent).trim()).length""")
            assert unnamed == 0
            items.nth(2).get_by_role("button", name="earlier in Up Next").first.focus()
            page.keyboard.press("Enter")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not any(a == "queue_move" for a, _ in rig.calls):
                page.wait_for_timeout(100)
            moves = [payload for action, payload in rig.calls if action == "queue_move"]
            assert moves and moves[0]["id"] == "q2" and moves[0]["position"] == 1
            assert not errors, errors
        finally:
            context.close()
            browser.close()


class _RealQueueRig(PortalRig):
    """Portal over the production queue mixin: real ids, revisions and 409 fencing."""

    def __init__(self, paths):
        from cast_portal_queue import PortalQueueMixin

        class Host(PortalQueueMixin):
            queue_durations: dict = {}
            now_playing = None
            session = None
            busy = False
            selected_index = None

            def _rebuild_queue(self):
                pass

            def _remove_queue(self, index, expected_revision=None):
                self.queue.pop(index)

        self.host_obj = host = Host()
        host.queue = list(paths)
        self.calls = []

        def dispatch(action, payload):
            self.calls.append((action, payload))
            if action == "status":
                rows = host._portal_queue_status()
                revision = host._portal_observe_queue()
                playing = bool(host.now_playing)
                return {"title": "Current film" if playing else "",
                        "state": "PLAYING" if playing else "STOPPED", "queue": rows,
                        "queue_total": len(host.queue), "queue_revision": revision}
            return host._portal_queue_action(action, payload)

        self.queue = []
        import threading
        import time
        self.server = portal._PortalHTTPServer(("127.0.0.1", 0), "1234", dispatch,
                                               uploads=None, clock=time.monotonic)
        self.server.pin_required = False
        # The desktop publishes a snapshot that SSE watches; mirror that seam.
        def status_peek():
            revision = host._portal_observe_queue()
            return revision, {"queue": host._portal_queue_status(), "queue_total": len(host.queue),
                              "queue_revision": revision, "state": "STOPPED"}

        self.server.status_peek = status_peek
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_two_browsers_see_each_others_moves_and_stale_move_recovers():
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/private/song{i}.mp3" for i in range(5)])
    origin = f"http://{rig.host}"

    def titles(page):
        return page.evaluate("[...document.querySelectorAll('#queue .queue-item')].map(e=>e.querySelector('.queue-title,strong,span').textContent.trim())")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        pages = []
        errors = []
        for name in ("Ann", "Ben"):
            context = browser.new_context(viewport={"width": 390, "height": 800}, service_workers="block")
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill(name)
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            page.locator("#queue .queue-item").nth(4).wait_for()
            pages.append(page)
        ann, ben = pages
        try:
            before = titles(ben)
            started = time.monotonic()
            ann.locator("#queue .queue-item").nth(1).get_by_role("button", name="later in Up Next").first.click()
            ben.wait_for_function(
                "(previous) => JSON.stringify([...document.querySelectorAll('#queue .queue-item')].map(e=>e.querySelector('.queue-title,strong,span').textContent.trim())) !== JSON.stringify(previous)",
                arg=before, timeout=8000)
            after_ben = titles(ben)
            assert time.monotonic() - started < 1.0, "owner budget is 0.5s p95; 1s guards flakes"
            assert after_ben != before and after_ben == titles(ann), (before, after_ben, titles(ann))
            assert not errors, errors
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_three_browsers_announce_and_converge_on_move_while_playing():
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/private/song{i}.mp3" for i in range(5)])
    rig.host_obj.now_playing = "/private/current-film.mkv"
    entered, release = threading.Event(), threading.Event()
    original_action = rig.host_obj._portal_queue_action

    def delayed_move(action, payload):
        if action == "queue_move":
            entered.set()
            if not release.wait(3):
                raise RuntimeError("test did not release the queue move")
        return original_action(action, payload)

    rig.host_obj._portal_queue_action = delayed_move
    origin = f"http://{rig.host}"

    def titles(page):
        return page.evaluate("[...document.querySelectorAll('#queue .queue-item')].map(e=>e.querySelector('.queue-title,strong,span').textContent.trim())")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        pages = []
        try:
            for name in ("Ann", "Ben", "Cal"):
                page = browser.new_page(viewport={"width": 390, "height": 800}, service_workers="block")
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill(name)
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').click()
                page.locator("#queue .queue-item").nth(4).wait_for()
                pages.append(page)
            ann, ben, cal = pages
            previous = titles(ben)
            moved_title = ann.locator("#queue .queue-item").nth(1).locator("strong").inner_text()
            ann.locator("#queue .queue-item").nth(1).get_by_role(
                "button", name="later in Up Next").first.click()
            assert entered.wait(2), "the move request did not reach the room handler"
            feedback = ann.locator("#queueFeedback")
            assert feedback.get_attribute("role") == "status"
            assert feedback.get_attribute("aria-live") == "polite"
            assert f"Moving {moved_title} from position 2 of 5 to position 3" in feedback.text_content()
            # The optimistic announcement names the next list update (#4393).
            assert "Updating Up Next" in feedback.text_content()
            release.set()
            feedback.filter(
                has_text=f"{moved_title} moved to position 3 of 5").wait_for(timeout=5000)
            for page in (ben, cal):
                page.wait_for_function(
                    "(before) => JSON.stringify([...document.querySelectorAll('#queue .queue-item')].map(e=>e.querySelector('.queue-title,strong,span').textContent.trim())) !== JSON.stringify(before)",
                    arg=previous, timeout=5000,
                )
            # The dedicated 20-move test below owns latency budgets. Keep this
            # case focused on accepted feedback, all-client convergence and
            # playback preservation so browser startup load cannot flake it.
            assert titles(ann) == titles(ben) == titles(cal)
            assert rig.host_obj.now_playing == "/private/current-film.mkv"
            assert all(page.locator("#queueFeedback").get_attribute("role") == "status"
                       and page.locator("#queueFeedback").get_attribute("aria-live") == "polite"
                       for page in pages)
            row = ann.locator("#queue .queue-item").nth(2)
            assert row.locator(".queue-position").inner_text() == "03"
            assert row.get_attribute("aria-posinset") == "3"
            assert row.get_attribute("aria-setsize") == "5"
        finally:
            release.set()
            browser.close()


LOAD_HEADROOM = 3  # shared-host slack on the idle-host budgets; see the assertion below


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_three_browser_queue_ack_and_revision_visibility_p95():
    """Measure local move acknowledgement separately from the other clients' SSE update."""
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/private/song{i}.mp3" for i in range(5)])
    origin = f"http://{rig.host}"

    def titles(page):
        return page.evaluate("[...document.querySelectorAll('#queue .queue-item')].map(e=>e.querySelector('.queue-title,strong,span').textContent.trim())")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        pages = []
        try:
            for name in ("Ann", "Ben", "Cal"):
                page = browser.new_page(viewport={"width": 390, "height": 800}, service_workers="block")
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill(name)
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').click()
                page.locator("#queue .queue-item").nth(4).wait_for()
                pages.append(page)
            ann, ben, cal = pages
            ann.evaluate("""() => {
                window.__queueAckTitle = null;
                window.__queueAckAt = null;
                new MutationObserver(() => {
                    const title = window.__queueAckTitle;
                    if (title && window.__queueAckAt === null) {
                        const text = document.getElementById('queueFeedback').textContent;
                        if (text.includes('Move accepted; waiting for the updated Up Next order.') ||
                            text.includes(title + ' moved to position 2'))
                            window.__queueAckAt = Date.now();
                    }
                }).observe(document.getElementById('queueFeedback'),
                           {childList: true, characterData: true, subtree: true});
            }""")
            for page in pages:
                page.evaluate("""() => {
                    window.__queueRevisionAt = null;
                    new MutationObserver(() => {
                        if (window.__queueRevisionAt === null) {
                            const rows = [...document.querySelectorAll('#queue .queue-item')]
                                .map(e => e.querySelector('.queue-title,strong,span').textContent.trim());
                            if (JSON.stringify(rows) !== window.__queueBefore)
                                window.__queueRevisionAt = Date.now();
                        }
                    }).observe(document.getElementById('queue'),
                               {childList: true, characterData: true, subtree: true});
                }""")
            local_ack_ms = []
            all_client_ms = []
            for _ in range(20):
                previous = titles(ann)
                assert previous == titles(ben) == titles(cal)
                moved = previous[0]
                for page in pages:
                    page.evaluate("""rows => {
                        window.__queueBefore = JSON.stringify(rows);
                        window.__queueRevisionAt = null;
                    }""", previous)
                ann.evaluate("""title => {
                    window.__queueAckTitle = title;
                    window.__queueAckAt = null;
                    window.__queueActionStarted = Date.now();
                    const button = document.querySelector(
                        '#queue .queue-item [data-queue-action="move-later"]');
                    if (!button) throw Error('the first queue item has no move-later button');
                    button.click();
                }""", moved)
                ann.wait_for_function(
                    "title => document.getElementById('queueFeedback').textContent.includes(title + ' moved to position 2')",
                    arg=moved, timeout=5000)
                expected = [previous[1], previous[0], *previous[2:]]
                for page in (ben, cal):
                    page.wait_for_function(
                        "before => JSON.stringify([...document.querySelectorAll('#queue .queue-item')].map(e=>e.querySelector('.queue-title,strong,span').textContent.trim())) !== JSON.stringify(before)",
                        arg=previous, timeout=5000)
                assert titles(ann) == titles(ben) == titles(cal) == expected
                samples = [page.evaluate("window.__queueRevisionAt") for page in pages]
                ack_at, start_at = ann.evaluate("[window.__queueAckAt, window.__queueActionStarted]")
                assert ack_at is not None and all(value is not None for value in samples)
                local_ack_ms.append(ack_at - start_at)
                all_client_ms.append(max(samples) - start_at)
            assert len(local_ack_ms) == len(all_client_ms) == 20
            local_p95 = sorted(local_ack_ms)[math.ceil(.95 * len(local_ack_ms)) - 1]
            all_client_p95 = sorted(all_client_ms)[math.ceil(.95 * len(all_client_ms)) - 1]
            print(f"#324 queue p95: local ack={local_p95:.1f} ms; all-client revision={all_client_p95:.1f} ms")
            # Product budgets are 150 ms / 500 ms on an idle host. This test shares the machine with
            # the whole suite, so it fails only past LOAD_HEADROOM x the budget (still far below the
            # 1 s+ a polling-style regression would show) and prints the measured values above.
            assert local_p95 <= 150 * LOAD_HEADROOM, f"local move acknowledgement p95 {local_p95:.1f} ms exceeds {150 * LOAD_HEADROOM} ms"
            assert all_client_p95 <= 500 * LOAD_HEADROOM, f"three-client revision visibility p95 {all_client_p95:.1f} ms exceeds {500 * LOAD_HEADROOM} ms"
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_queue_over_the_status_cap_is_disclosed_not_silently_truncated():
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/p/s{i}.mp3" for i in range(130)])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        page = browser.new_page(viewport={"width": 390, "height": 800}, service_workers="block")
        try:
            page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
            page.locator("#name").fill("Ann")
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            page.locator("#queue .queue-item").nth(99).wait_for()
            assert page.locator("#queueCount").text_content() == "100 of 130 shown"
            page.locator("[data-queue-more]").click()
            page.locator("#queue .queue-item").nth(129).wait_for()
            assert page.locator("#queueCount").text_content() == "130 waiting"
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_stale_move_is_rejected_explained_and_the_list_catches_up():
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/private/song{i}.mp3" for i in range(4)])
    origin = f"http://{rig.host}"
    live = {"on": True}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        page = browser.new_page(viewport={"width": 390, "height": 800}, service_workers="block")

        def gate(route):  # freeze this client's view: no events, no status polls
            if live["on"] or "/api/action" in route.request.url or "/api/events" not in route.request.url \
                    and "/api/status" not in route.request.url:
                route.continue_()
            else:
                route.abort()

        page.route("**/*", gate)
        try:
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Ben")
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            page.locator("#queue .queue-item").nth(3).wait_for()
            stale_revision = page.evaluate("queueRevision")
            stale_item_id = page.locator("#queue .queue-item").nth(1).get_attribute("data-queue-id")
            live["on"] = False
            page.evaluate("roomEvents.stop()")
            page.evaluate(SETTLED)  # the stopped event stream has drained
            host = rig.host_obj  # another participant reorders: Ben's revision is now stale
            host.queue.insert(0, host.queue.pop(3))
            current_revision = host._portal_observe_queue()
            assert current_revision > stale_revision
            # Force the command to carry the captured revision even if an already-open
            # event stream delivered the concurrent change before it was stopped.
            page.evaluate("""({revision,id}) => {
                queueRevision=revision;
                const row=[...document.querySelectorAll('#queue .queue-item')]
                    .find(item=>item.dataset.queueId===id);
                if(!row) throw Error('the stale queue item disappeared before the edit');
                row.querySelector('[data-queue-action="move-later"]').click();
            }""", {"revision": stale_revision, "id": stale_item_id})
            page.locator("#queueFeedback").filter(has_text="not applied").wait_for(timeout=5000)
            assert "Up Next changed" in page.locator("#queueFeedback").text_content()
            moves = [p for a, p in rig.calls if a == "queue_move"]
            assert moves and moves[-1]["queue_revision"] == stale_revision, (
                "client never sent the captured stale revision")
            assert host.queue[0].endswith("song3.mp3") and host.queue[1].endswith("song0.mp3")  # not corrupted
            live["on"] = True
            page.evaluate("roomEvents.start()")
            page.wait_for_function(
                "() => document.querySelector('#queue .queue-item').textContent.includes('song3')", timeout=8000)
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_320px_with_200_percent_text_has_no_horizontal_scroll():
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/p/Some quite long song title number {i}.mp3" for i in range(6)])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        page = browser.new_page(viewport={"width": 320, "height": 640}, service_workers="block")
        try:
            page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
            page.locator("#name").fill("Ann")
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            page.locator("#queue .queue-item").nth(5).wait_for()
            page.add_style_tag(content="html{font-size:200% !important}")
            page.evaluate(SETTLED)  # 200% text reflowed
            width, inner = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
            assert width <= inner, f"{width}px wide in {inner}px at 200% text"
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_queue_selection_toolbar_selects_only_shown_rows_and_clears():
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/private/song{i}.mp3" for i in range(105)])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
        try:
            page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
            page.locator("#name").fill("Queue manager")
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            page.locator("#queue .queue-item").nth(99).wait_for()
            assert page.locator("#homePanel").is_hidden()
            assert page.locator("#queuePanel").is_visible()
            assert page.locator('nav a[href="#queuePanel"]').get_attribute("aria-current") == "page"
            assert page.locator("#queuePanel").evaluate(
                "el => getComputedStyle(el).gridColumnStart") == "1"
            page.locator("#selectVisibleQueue").click()
            assert page.locator("#queue .queue-select:checked").count() == 100
            assert "100" in page.locator("#queueSelectionCount").inner_text()
            page.locator("#queue [data-queue-more]").click()
            assert page.locator("#queue .queue-select:checked").count() == 100
            page.locator("#selectVisibleQueue").click()
            assert page.locator("#queue .queue-select:checked").count() == 105
            page.locator("#clearQueueSelection").click()
            assert page.locator("#queue .queue-select:checked").count() == 0
            assert page.locator("#removeSelectedQueue").is_disabled()
            assert not any(action == "queue_remove" for action, _ in rig.calls)
            page.set_viewport_size({"width": 320, "height": 640})
            assert page.locator("#homePanel").is_hidden()
            assert page.locator("#queuePanel").is_visible()
            width, inner = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
            assert width <= inner
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_batch_queue_edit_moves_then_removes_in_one_revision_each():
    from playwright.sync_api import sync_playwright

    paths = [f"/private/song{i}.mp3" for i in range(5)]
    rig = _RealQueueRig(paths.copy())
    rig.host_obj.now_playing = "/private/current-film.mkv"
    origin = f"http://{rig.host}"

    def order(page):
        return page.locator("#queue .queue-item strong").all_text_contents()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            pages = []
            for name in ("Batch editor", "Observer"):
                page = browser.new_page(viewport={"width": 1280, "height": 800},
                                        service_workers="block")
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill(name)
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').click()
                page.locator("#queue .queue-item").nth(4).wait_for()
                pages.append(page)
            editor, observer = pages
            before = order(editor)
            revision = rig.host_obj._portal_observe_queue()
            editor.locator("#queue .queue-select").nth(1).check()
            editor.locator("#queue .queue-select").nth(3).check()
            editor.locator("#moveSelectedEarlier").click()
            editor.locator("#queueFeedback").filter(has_text="Selected items moved together").wait_for()
            moved = [before[i] for i in (1, 0, 3, 2, 4)]
            observer.wait_for_function(
                "(expected) => JSON.stringify([...document.querySelectorAll('#queue .queue-item strong')].map(x=>x.textContent)) === JSON.stringify(expected)",
                arg=moved)
            editor.wait_for_function(
                "(expected) => JSON.stringify([...document.querySelectorAll('#queue .queue-item strong')].map(x=>x.textContent)) === JSON.stringify(expected)",
                arg=moved)
            assert rig.host_obj._portal_observe_queue() == revision + 1
            assert editor.locator("#queue .queue-select:checked").count() == 2
            editor.once("dialog", lambda dialog: dialog.accept())
            editor.locator("#removeSelectedQueue").click()
            observer.wait_for_function(
                "() => document.querySelectorAll('#queue .queue-item').length === 3")
            assert order(observer) == [before[i] for i in (0, 2, 4)]
            assert rig.host_obj._portal_observe_queue() == revision + 2
            assert rig.host_obj.now_playing == "/private/current-film.mkv"
            edits = [(action, payload) for action, payload in rig.calls
                     if action in {"queue_move", "queue_remove"}]
            assert len(edits) == 2 and all(len(payload["ids"]) == 2 for _, payload in edits)
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_queue_title_drag_reorders_and_file_drop_selects_without_casting():
    from playwright.sync_api import sync_playwright

    paths = [f"/private/song{i}.mp3" for i in range(4)]
    rig = _RealQueueRig(paths.copy())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        page = browser.new_page(viewport={"width": 1280, "height": 800},
                                service_workers="block")
        try:
            page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
            page.locator("#name").fill("Drag editor")
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            rows = page.locator("#queue .queue-item")
            rows.nth(3).wait_for()
            before = rows.locator("strong").all_text_contents()
            # Use the real pointer gesture; the hover detail animation must
            # not move the intended target once the native drag begins.
            handle = rows.nth(0).locator("strong[data-queue-drag]")
            target_handle = rows.nth(2).locator("strong[data-queue-drag]")
            target_handle.scroll_into_view_if_needed()
            handle.hover()
            start = handle.bounding_box()
            assert start is not None
            x, y = start["x"] + start["width"] / 2, start["y"] + start["height"] / 2
            page.mouse.down()
            try:
                page.mouse.move(x + 12, y + 4, steps=4)
                page.wait_for_function("() => document.querySelector('#queue').dataset.dragging === 'true'")
                # Recompute after dragstart collapses hover-only details.
                target_handle.scroll_into_view_if_needed()
                target = target_handle.bounding_box()
                assert target is not None
                tx, ty = target["x"] + target["width"] / 2, target["y"] + target["height"] / 2
                assert page.evaluate("([x,y]) => !!document.elementFromPoint(x,y)?.closest('[data-queue-id]')", [tx, ty])
                page.mouse.move(tx, ty, steps=8)
                # Chromium needs a subsequent move over the final target to
                # deliver dragover consistently.
                page.mouse.move(tx + 1, ty)
                page.wait_for_function("() => !!document.querySelector('#queue .drag-target')")
            finally:
                page.mouse.up()
            page.wait_for_function("() => document.querySelector('#queue').dataset.dragging !== 'true'")
            page.wait_for_function(
                "(expected) => JSON.stringify([...document.querySelectorAll('#queue [data-queue-id] strong')].map(x=>x.textContent)) === JSON.stringify(expected)",
                arg=[before[i] for i in (1, 2, 0, 3)])
            assert rig.host_obj.queue == [paths[i] for i in (1, 2, 0, 3)]
            # The row moves before the room answers; its reply is announced, and only then is a file dropped.
            page.locator("#queueFeedback").filter(has_text="moved to position 3 of 4").wait_for(timeout=8000)
            page.evaluate("""() => {
                const data = new DataTransfer();
                data.items.add(new File(["test"], "example.mp4", {type:"video/mp4"}));
                document.getElementById("queuePanel").dispatchEvent(
                    new DragEvent("drop", {dataTransfer:data,bubbles:true,cancelable:true}));
            }""")
            assert page.locator("#videoFile").evaluate("input => input.files[0].name") == "example.mp4"
            assert page.locator("#uploadQueue").is_checked()
            assert "Files selected" in page.locator("#queueFeedback").inner_text()
            assert not any(action in {"queue_add", "cast_upload"} for action, _ in rig.calls)
        finally:
            browser.close()


def test_room_status_is_before_all_blades_in_document_order():
    from html.parser import HTMLParser

    class IDs(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids = []
        def handle_starttag(self, tag, attrs):
            self.ids.extend(value for key, value in attrs if key == "id")

    parser = IDs()
    parser.feed(portal._page().decode())
    assert parser.ids.count("errorDash") == 1
    assert (parser.ids.index("dashboard") < parser.ids.index("errorDash")
            < parser.ids.index("homePanel") < parser.ids.index("queuePanel")
            < parser.ids.index("peoplePanel"))


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("width", [390, 820, 1440])
def test_panes_are_isolated_at_every_width_and_nested_anchors_clear_navigation(width):
    from playwright.sync_api import sync_playwright

    rig = PortalRig(queue=[{"id": "q1", "title": "Clip", "name": "clip.mp4"}])
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": width, "height": 800},
                                          service_workers="block")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Layout test")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for()
                from test_portal_pane_contract import BROWSER_ESSENTIALS, PANES, REQUIRED
                for blade in PANES:
                    page.locator(f'nav a[href="#{blade}"]').click()
                    page.wait_for_function("id => document.getElementById('dashboard').dataset.roomBlade===id", arg=blade)
                    page.locator(f"#{blade}").wait_for()
                    for message in ("", "Example status message"):
                        layout = page.evaluate("""message => {
                          document.getElementById('errorDash').textContent = message;
                          return {visible:[...document.querySelectorAll('#dashboard > section')]
                            .filter(el => el.getClientRects().length && getComputedStyle(el).display!=='none')
                            .map(el => el.id), width:document.documentElement.scrollWidth, inner:innerWidth};
                        }""", message)
                        assert layout["visible"] == [blade], (width, blade, layout)
                        assert layout["width"] <= layout["inner"]
                        inventory = page.evaluate("""required => Object.entries(required).flatMap(([owner, ids]) =>
                          ids.map(id => {
                            const el=document.getElementById(id);
                            return {id, owner:el?.closest('#dashboard > section')?.id,
                              expected:owner, count:document.querySelectorAll('#'+id).length,
                              visible:!!el?.getClientRects().length};
                          }))""", REQUIRED)
                        assert all(row["count"] == 1 and row.get("owner") == row["expected"]
                                   for row in inventory), inventory
                        assert not any(row["visible"] and row["expected"] != blade for row in inventory)
                    # Required controls that are not state/capability dependent
                    # must actually be visible, not merely present in the DOM.
                    for ident in BROWSER_ESSENTIALS[blade]:
                        assert page.locator(f"#{ident}").is_visible(), (blade, ident)
                    assert page.locator('nav a[aria-current="page"]').count() == 1
                    assert page.locator(f'nav a[href="#{blade}"]').get_attribute("aria-current") == "page"
                page.go_back()
                page.wait_for_function("() => document.getElementById('dashboard').dataset.roomBlade==='peoplePanel'")
                page.go_forward()
                page.wait_for_function("() => document.getElementById('dashboard').dataset.roomBlade==='advancedPanel'")
                page.evaluate("location.hash='#nonexistent-pane'")
                page.wait_for_function("() => !document.getElementById('dashboard').dataset.roomBlade")
                assert page.locator("#homePanel").is_visible()
                assert not page.locator("#queuePanel").is_visible()
                page.evaluate("document.getElementById('errorDash').textContent = ''")
                page.locator('nav a[href="#queuePanel"]').click()
                page.locator("#queuePanel").wait_for()
                page.evaluate("location.hash = '#linkAcquisition'")
                # From 1100 px the nav is a fixed left rail (#6850): it never covers content from above.
                page.wait_for_function("""() => {
                  const nav = document.querySelector('#dashboard nav'), box = nav.getBoundingClientRect();
                  const rail = getComputedStyle(nav).position === 'fixed' && box.width < innerWidth / 2;
                  return location.hash === '#linkAcquisition' && (rail ||
                    document.getElementById('linkAcquisition').getBoundingClientRect().top >= box.bottom - 1);
                }""")
            finally:
                context.close()
                browser.close()
    finally:
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("width", [320, 768, 1440])
def test_global_transfer_badge_persists_on_other_blades(width, tmp_path):
    from io import BytesIO
    from types import SimpleNamespace

    from playwright.sync_api import sync_playwright, expect

    import portal_uploads

    # Exercise the authoritative server projection for BOTH polling and SSE.
    # Intercepting only /api/status creates a fictitious transfer that the next
    # real event legitimately removes.
    now = [100.0]
    uploads = portal_uploads.UploadManager(
        tmp_path / "uploads", clock=lambda: now[0],
        disk_usage=lambda _: SimpleNamespace(free=10 * 1024**3))
    try:
        created = uploads.create("test-transfer-owner", "Clip.mp4", 100, queue_only=True)
        now[0] += portal_uploads.CHECKPOINT_SECONDS + 1
        uploads.append("test-transfer-owner", created["id"], "bytes 0-39/100", 40, BytesIO(b"x" * 40))
        uploads.append("test-transfer-owner", created["id"], "bytes 40-49/100", 10, BytesIO(b"x" * 10))
        row, = uploads.room_transfers()
        assert (row["received"], row["committed"], row["size"]) == (50, 40, 100)
        rig = PortalRig(uploads=uploads)
        rig.server.pin_required = False
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
                page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
                try:
                    page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
                    badge = page.locator("#barTransfers")
                    assert not badge.is_visible()
                    page.locator("#name").fill("Transfer indicator")
                    page.locator("#loginForm button").click()
                    page.locator("#dashboard").wait_for()
                    expect(badge).to_be_visible()
                    expect(badge).to_have_attribute("aria-label", "1 file transfer · 50% · Open Queue")
                    page.locator('nav a[href="#findPanel"]').click()
                    assert badge.is_visible()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    # A real change must reach the client on the existing status
                    # transport while another pane is selected.
                    uploads.append("test-transfer-owner", created["id"], "bytes 50-59/100", 10, BytesIO(b"x" * 10))
                    expect(badge).to_have_attribute("aria-label", "1 file transfer · 60% · Open Queue")
                    assert badge.is_visible()
                    badge.click()
                    page.locator("#queuePanel").wait_for()
                    expect(page.locator("#queue")).to_contain_text("Durably saved 40 B")
                finally:
                    browser.close()
        finally:
            rig.close()
    finally:
        uploads.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("width", [320, 1440])
def test_active_queue_details_expand_and_accepted_rows_are_compact(width):
    from playwright.sync_api import sync_playwright, expect

    rig = PortalRig(queue=[
        {"id": "accepted", "title": "Accepted film", "media_kind": "video", "duration": 90},
        {"id": "neighbour", "title": "Neighbour film", "media_kind": "video", "duration": 90},
    ])
    rig.server.pin_required = False
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block", reduced_motion="reduce")
            try:
                page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
                page.locator("#name").fill("Adaptive queue")
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').first.click()
                accepted = page.locator('#queue [data-queue-id="accepted"]')
                expect(accepted).to_be_visible()
                expect(accepted).to_have_attribute("data-expanded", "false")
                page.mouse.move(0, 0)
                details = accepted.locator(".queue-row-inspect")
                expect(details).to_be_hidden()
                compact = accepted.bounding_box()["height"]
                if width == 1440:
                    assert compact <= 76, compact
                # YouTube links create a second inspector child. A collapsed
                # inspector must not leave an implicit grid track for that child.
                page.evaluate("""() => {
                    const detail = document.querySelector('#queue [data-queue-id="accepted"] .queue-row-inspect');
                    const extra = document.createElement('div'); extra.id = 'inspection-probe';
                    extra.style.height = '100px'; detail.append(extra);
                }""")
                assert abs(accepted.bounding_box()["height"] - compact) <= 1
                page.locator("#inspection-probe").evaluate("el => el.remove()")
                neighbour = page.locator('#queue [data-queue-id="neighbour"]')
                neighbour_details = neighbour.locator(".queue-row-inspect")
                expect(neighbour_details).to_be_hidden()
                neighbour_compact = neighbour.bounding_box()["height"]
                accepted.focus()
                expect(details).to_be_visible()
                assert accepted.bounding_box()["height"] > compact
                page.locator("#queueHeading").focus()
                expect(details).to_be_hidden()
                accepted.hover()
                expect(details).to_be_visible()
                expect(details).to_contain_text("Type")
                expect(details).to_contain_text("Length")
                expect(details).to_contain_text("Source")
                expect(details).to_contain_text("Preparation")
                assert accepted.bounding_box()["height"] > compact
                expect(neighbour_details).to_be_hidden()
                assert abs(neighbour.bounding_box()["height"] - neighbour_compact) <= 1
                # The detail is part of the row, not a transient tooltip.
                details.hover()
                expect(details).to_be_visible()
                expect(accepted).to_have_attribute("data-expanded", "false")
                page.mouse.move(0, 0)
                expect(details).to_be_hidden()
                assert abs(accepted.bounding_box()["height"] - compact) <= 1
                # Moving to a different row transfers disclosure, not selection.
                neighbour.hover()
                expect(neighbour_details).to_be_visible()
                expect(details).to_be_hidden()
                assert neighbour.bounding_box()["height"] > neighbour_compact
                page.mouse.move(0, 0)
                expect(neighbour_details).to_be_hidden()
                assert abs(neighbour.bounding_box()["height"] - neighbour_compact) <= 1
                accepted.locator('[data-queue-action="play"]').focus()
                expect(details).to_be_visible()
                expect(neighbour_details).to_be_hidden()
                page.locator("#queueHeading").focus()
                expect(details).to_be_hidden()
                assert abs(accepted.bounding_box()["height"] - compact) <= 1
                page.evaluate("""() => renderRoomTransfers({room_transfers:[{id:'transfer', title:'Incoming clip', stage:'receiving', received:5000000, committed:4000000, size:10000000, media_kind:'video', intent:'queue'}]})""")
                active = page.locator('#queue [data-incoming-id="stransfer"]')
                # Render and read in one step: a host poll re-render between separate expects
                # (slow under load) legitimately replaces this injected row, so asserting across
                # several round trips raced the page's own refresh, not the product. The page
                # paints transfer rows on the next animation frame (paintIncomingSoon), so wait
                # two frames inside the same evaluate; reading synchronously saw no row yet.
                row = page.evaluate("""async () => {
                    renderRoomTransfers({room_transfers:[{id:'transfer', title:'Incoming clip', stage:'receiving', received:5000000, committed:4000000, size:10000000, media_kind:'video', intent:'queue'}]});
                    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                    const e = document.querySelector('#queue [data-incoming-id="stransfer"]');
                    if(!e)return null;
                    const inspect=e.querySelector('.queue-row-inspect');
                    const compact=e.getBoundingClientRect().height;
                    const closed=getComputedStyle(inspect).display==='none';
                    e.focus({preventScroll:true});
                    const open=getComputedStyle(inspect).display==='grid';
                    const expandedHeight=e.getBoundingClientRect().height;
                    document.getElementById('queueHeading').focus({preventScroll:true});
                    return {expanded: e.dataset.expanded, text: e.textContent,
                            closed, open, compact, expandedHeight,
                            restored:e.getBoundingClientRect().height,
                            progress: e.querySelector('progress') && e.querySelector('progress').value};
                }""")
                assert row, "the injected transfer row did not render"
                assert row["expanded"] == "false" and row["closed"] and row["open"], row
                assert row["expandedHeight"] > row["compact"], row
                assert abs(row["restored"] - row["compact"]) <= 1, row
                for part in ("50%", "Durable bytes", "Time left"):
                    assert part in row["text"], (part, row["text"])
                assert row["progress"] == 5000000, row
                page.evaluate("""() => renderRoomTransfers({room_transfers:[{id:'transfer', title:'Incoming clip', stage:'verifying', received:10000000, committed:10000000, size:10000000, media_kind:'video', intent:'queue'}]})""")
                expect(active).to_contain_text("Checking")
                page.evaluate("() => renderRoomTransfers({room_transfers:[]})")
                expect(active).to_have_count(0)
                expect(accepted).to_have_attribute("data-expanded", "false")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            finally:
                browser.close()
    finally:
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_served_browser_retries_and_removes_restored_failed_link_jobs(tmp_path):
    """A real served page exposes both host actions and sends them to the room."""
    from playwright.sync_api import sync_playwright
    import link_acquisition

    class NoNetworkProvider:
        def capabilities(self):
            return {"youtube": True, "magnet": True}

        def acquire(self, *_args, **_kwargs):
            pytest.fail("browser retry must not start an external acquisition")

    rig = PortalRig()
    rig.server.pin_required = False
    rig.server.is_host_client = lambda _client: True
    jobs = link_acquisition.LinkJobs(
        tmp_path, NoNetworkProvider(),
        lambda *_args: pytest.fail("browser retry must not deliver media"),
        rig.server.session_key_active,
    )
    jobs._start_worker = lambda _job: None
    fixtures = (
        ("a" * 24, "https://www.youtube.com/watch?v=abcdefghijk", "Retry restored video"),
        ("b" * 24, "magnet:?xt=urn:btih:" + "c" * 40, "Remove restored torrent"),
    )
    for job_id, url, title in fixtures:
        jobs._jobs[job_id] = link_acquisition._Job(
            job_id, "", "restored", link_acquisition.parse_link(url),
            stage="failed", title=title, error="Previous attempt failed",
        )
    rig.server.link_jobs = jobs
    origin = f"http://{rig.host}"

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": 390, "height": 800}, service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Owner")
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').click()

                retry_id, remove_id = fixtures[0][0], fixtures[1][0]
                retry_row = page.locator(f'#queue .queue-item[data-incoming-id="j{retry_id}"]')
                remove_row = page.locator(f'#queue .queue-item[data-incoming-id="j{remove_id}"]')
                retry_row.wait_for()
                remove_row.wait_for()
                for row, title in ((retry_row, "Retry restored video"),
                                   (remove_row, "Remove restored torrent")):
                    assert row.get_by_role("button", name=f"Retry download of {title}").is_visible()
                    assert row.get_by_role("button", name=f"Remove failed download of {title}").is_visible()
                retry_row.get_by_role("button", name="Retry download of Retry restored video").click()
                page.locator("#queueFeedback").filter(has_text="Retry accepted").wait_for(timeout=5000)
                page.wait_for_function(
                    """id => !document.querySelector('[data-incoming-id="j'+id+'"]')
                       && [...document.querySelectorAll('#queue .queue-item')]
                            .some(row => row.dataset.stage === 'pending')""",
                    arg=retry_id, timeout=5000,
                )

                remove_row = page.locator(f'#queue .queue-item[data-incoming-id="j{remove_id}"]')
                remove_row.get_by_role(
                    "button", name="Remove failed download of Remove restored torrent"
                ).click()
                page.locator("#queueFeedback").filter(has_text="Failed download removed").wait_for(timeout=5000)
                remove_row.wait_for(state="detached", timeout=5000)
                assert not errors, errors
            finally:
                context.close()
                browser.close()
    finally:
        jobs.close()
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("width,theme", [(390, "light"), (1672, "dark")])
def test_failed_queue_actions_survive_session_expiry_navigation_and_reload(tmp_path, width, theme):
    """Exercise real room status and action authority, not injected DOM."""
    from playwright.sync_api import sync_playwright, expect
    import link_acquisition

    class NoNetworkProvider:
        def capabilities(self):
            return {"youtube": True, "magnet": True}

        def acquire(self, *_args, **_kwargs):
            pytest.fail("external acquisition is forbidden")

    rig = PortalRig()
    rig.server.pin_required = False
    jobs = None
    try:
        token, _, participant = rig.server.create_session("Previous browser")
        previous = rig.server._session_key(token)
        scheduled = []
        jobs = link_acquisition.LinkJobs(
            tmp_path, NoNetworkProvider(), lambda *_args: pytest.fail("unexpected media delivery"),
            rig.server.session_key_active,
        )
        jobs._start_worker = scheduled.append
        fixtures = [
            ("a" * 24, "https://www.youtube.com/watch?v=abcdefghijk"),
            ("b" * 24, "magnet:?xt=urn:btih:" + "c" * 40),
        ]
        for ident, url in fixtures:
            jobs._jobs[ident] = link_acquisition._Job(
                ident, previous, "fixture", link_acquisition.parse_link(url),
                stage="failed", title="Same title", error="Previous attempt failed",
            )
        rig.server.link_jobs = jobs
        rig.server.is_host_client = lambda _client: True
        origin = f"http://{rig.host}"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": width, "height": 800},
                                          color_scheme=theme, service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Current host")
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').click()
                rows = [page.locator(f'#queue [data-incoming-id="j{ident}"]') for ident, _ in fixtures]
                for row in rows:
                    expect(row).to_be_visible()
                    # Failed acquisitions are shared work (#7615): an admitted host sees the
                    # actions while the original browser session is still active.
                    expect(row.get_by_role("button", name="Retry download of Same title")).to_have_count(1)
                    expect(row.get_by_role("button", name="Remove failed download of Same title")).to_have_count(1)
                assert rig.server.revoke_participant(participant.id) == 1
                page.evaluate("refresh()")

                def assert_actions():
                    for row in rows:
                        for name in ("Retry download of Same title", "Remove failed download of Same title"):
                            button = row.get_by_role("button", name=name, exact=True)
                            expect(button).to_be_visible()
                            expect(button).to_be_enabled()
                            box = button.bounding_box()
                            assert box and box["width"] > 0 and box["height"] > 0
                            assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

                assert_actions()
                page.locator('nav a[href="#findPanel"]').click()
                page.locator('nav a[href="#queuePanel"]').click()
                assert_actions()
                page.reload(wait_until="domcontentloaded")
                page.locator("#dashboard").wait_for()
                page.locator('nav a[href="#queuePanel"]').click()
                assert_actions()
                rows[1].get_by_role("button", name="Retry download of Same title").click()
                expect(rows[1]).to_have_count(0)
                expect(rows[0]).to_be_visible()
                rows[0].get_by_role("button", name="Remove failed download of Same title").click()
                expect(rows[0]).to_have_count(0)
                assert len(scheduled) == 1 and scheduled[0].source.kind == "magnet"
                assert not errors, errors
            finally:
                context.close()
                browser.close()
    finally:
        if jobs is not None:
            jobs.close()
        rig.close()



@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_accepted_queue_classic_rail_geometry_and_theme(scheme, tmp_path):
    """P0 #7780: real served CSS, renderer and responsive geometry, not source strings."""
    from playwright.sync_api import sync_playwright, expect

    items = [
        {"id": "first", "title": "First film", "media_kind": "video", "duration": 90},
        {"id": "middle", "title": "Long media title " * 12, "media_kind": "audio",
         "duration": 120, "voted": True, "votes": 1},
        {"id": "last", "title": "Last film", "media_kind": "video"},
    ]
    rig = PortalRig(queue=items)
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": 1721, "height": 900},
                                          color_scheme=scheme, service_workers="block",
                                          reduced_motion="reduce")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Queue style guest")
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').first.click()
                rows = page.locator("#queue [data-queue-id]")
                expect(rows).to_have_count(3)
                expect(page.locator("#queueHeading")).to_have_text("Queue")
                for width, enlarged in [(1721, False), (1280, False), (1024, False),
                                        (320, False), (1280, True)]:
                    page.set_viewport_size({"width": width, "height": 900})
                    page.evaluate("(large) => document.documentElement.style.fontSize = large ? '200%' : ''",
                                  enlarged)
                    page.locator("#queueHeading").focus()
                    page.mouse.move(0, 0)
                    page.evaluate(SETTLED)
                    layout = rows.evaluate_all("""els => {
                      const toolbar = getComputedStyle(document.querySelector('#openUploadEntry'));
                      const props = ['backgroundImage','borderTopColor','borderTopWidth',
                                     'borderTopLeftRadius','fontWeight','boxShadow'];
                      const canvas = document.createElement('canvas');
                      canvas.width = canvas.height = 1;
                      const ctx = canvas.getContext('2d', {willReadFrequently:true});
                      function contrast(foreground, background) {
                        function rgb(color, backdrop) {
                          ctx.clearRect(0,0,1,1);
                          if(backdrop) {
                            ctx.fillStyle = backdrop;
                            ctx.fillRect(0,0,1,1);
                          }
                          ctx.fillStyle = color;
                          ctx.fillRect(0,0,1,1);
                          return [...ctx.getImageData(0,0,1,1).data].slice(0,3);
                        }
                        function lum(rgb) {
                          return rgb.map(v => v/255).map(v => v<=.04045 ? v/12.92 :
                            ((v+.055)/1.055)**2.4).reduce((sum,v,i) => sum+v*[.2126,.7152,.0722][i],0);
                        }
                        const a=lum(rgb(foreground,background)), b=lum(rgb(background));
                        return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
                      }
                      // A gradient hides the flat colour, so its every stop must be readable.
                      const painted = s => s.backgroundImage.match(/(?:rgba?|color|oklab|oklch)[(][^()]*[)]/g) || [s.backgroundColor];
                      return els.map((row, index) => {
                        const bounds = row.getBoundingClientRect();
                        const style = getComputedStyle(row);
                        const rail = row.querySelector('.queue-actions');
                        const probe = document.createElement('span');
                        const active = row.getAttribute('aria-current') === 'true';
                        const hasCurrent = !!row.parentElement.querySelector(':scope > .queue-item[aria-current="true"]');
                        const lead = active || (!hasCurrent && index === 0);
                        const mix = lead ? 16 : row.dataset.expanded === 'true' ? 38 : 34;
                        probe.style.backgroundColor = 'color-mix(in srgb,var(--info) '+mix+'%,var(--input))';
                        row.append(probe);
                        const expected = getComputedStyle(probe).backgroundColor;
                        probe.remove();
                        const textContrast = contrast(getComputedStyle(row.querySelector('strong')).color,
                                                      style.backgroundColor);
                        const metadataContrast = contrast(getComputedStyle(row.querySelector('.muted')).color,
                                                          style.backgroundColor);
                        const buttons = [...rail.querySelectorAll('button')].map(b => {
                          const s = getComputedStyle(b), box = b.getBoundingClientRect();
                          return {action:b.dataset.queueAction, classic:b.dataset.entryAction,
                            label:b.getAttribute('aria-label'), tip:b.title, disabled:b.disabled,
                            pressed:b.getAttribute('aria-pressed'), secondary:b.classList.contains('secondary'),
                            dangerContrast:b.dataset.queueAction==='remove'?Math.min(...painted(s).map(fill=>contrast(s.color,fill))):null,
                            height:box.height, width:box.width,
                            y:box.y, left:box.left, right:box.right,
                            inside:box.left >= bounds.left - 1 && box.right <= bounds.right + 1,
                            styleMatches:props.filter(p => s[p] !== toolbar[p])};
                        });
                        return {height:bounds.height, tint:style.backgroundColor, expected,
                          textContrast, metadataContrast,
                          wrap:getComputedStyle(rail).flexWrap, buttons,
                          title:row.querySelector('strong').textContent};
                      });
                    }""")
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                    for row in layout:
                        buttons = row["buttons"]
                        assert row["tint"] == row["expected"]
                        assert row["textContrast"] >= 4.5 and row["metadataContrast"] >= 4.5
                        assert [b["action"] for b in buttons] == [
                            "vote", "play", "move-earlier", "move-later", "next", "remove"]
                        assert [b["classic"] == "true" for b in buttons] == [False, True, False, False, False, False]
                        assert [b["secondary"] for b in buttons] == [False, False, True, True, True, True]
                        assert all(b["label"] and b["tip"] for b in buttons)
                        assert buttons[-1]["dangerContrast"] >= 4.5
                        assert all(b["height"] >= 44 and b["width"] >= 44 and b["inside"] for b in buttons)
                        assert not buttons[1]["styleMatches"], "Play must match the canonical primary component"
                        if row["wrap"] == "nowrap":
                            assert max(b["y"] for b in buttons) - min(b["y"] for b in buttons) <= 1
                            assert all(a["right"] <= b["left"] for a, b in zip(buttons, buttons[1:]))
                        if width in (1721, 1280) and not enlarged:
                            assert row["wrap"] == "nowrap"
                            assert 44 <= row["height"] <= 64
                    assert layout[0]["buttons"][2]["disabled"]
                    assert layout[0]["buttons"][4]["disabled"]
                    assert layout[-1]["buttons"][3]["disabled"]
                    assert layout[1]["title"] == items[1]["title"]
                    if width == 1721:
                        page.locator("#queue").screenshot(path=str(tmp_path / f"queue-{scheme}.png"))
                page.evaluate("document.documentElement.style.fontSize = ''")
                page.set_viewport_size({"width": 1721, "height": 900})
                page.reload(wait_until="domcontentloaded")
                page.locator('nav a[href="#queuePanel"]').first.click()
                expect(rows).to_have_count(3)
                expect(rows.nth(1).locator('[data-queue-action="play"]')).to_have_attribute(
                    "data-entry-action", "true")
                assert rows.nth(1).locator('[data-queue-action="remove"]').get_attribute("data-entry-action") is None
                selection = rows.nth(1).locator(".queue-select")
                selection.check()
                expect(selection).to_be_checked()
                expect(rows.nth(1).locator(".queue-row-inspect")).to_be_visible()
                selected_tint = rows.nth(1).evaluate("row => getComputedStyle(row).backgroundColor")
                assert selected_tint == rows.last.evaluate("row => getComputedStyle(row).backgroundColor")
                # Exercise the final CSS against an explicit idle/current transition
                # using the same DOM; production identity/order is tested separately.
                assert rows.evaluate_all("""els => {
                  const queue=els[0].parentElement;
                  const pinned=[...queue.querySelectorAll(':scope > .pinned[aria-current="true"]')];
                  const originals=els.map(el=>el.getAttribute('aria-current'));
                  const tint=el=>getComputedStyle(el).backgroundColor;
                  try {
                    pinned.forEach(el=>el.setAttribute('aria-current','false'));
                    els.forEach(el=>el.setAttribute('aria-current','false'));
                    const idle=tint(els[0]), waiting=tint(els[2]);
                    els[2].setAttribute('aria-current','true');
                    return idle!==waiting && tint(els[2])===idle && tint(els[0])===waiting;
                  } finally {
                    els.forEach((el,i)=>originals[i]===null?el.removeAttribute('aria-current'):
                      el.setAttribute('aria-current',originals[i]));
                    pinned.forEach(el=>el.setAttribute('aria-current','true'));
                  }
                }""")
            finally:
                context.close()
                browser.close()
    finally:
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("width,scheme", [(320, "light"), (1440, "dark")])
def test_queue_chooser_groups_and_clear_file_review_without_submitting(width, scheme):
    from playwright.sync_api import expect, sync_playwright

    rig = PortalRig(queue=[{"id": "accepted", "title": "Accepted film", "media_kind": "video"}])
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": width, "height": 900},
                                          color_scheme=scheme, reduced_motion="reduce",
                                          service_workers="block")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            mutations = []
            page.on("request", lambda req: mutations.append(req.url)
                    if req.method in ("POST", "PUT", "DELETE")
                    and ("/api/uploads" in req.url or "/api/link-jobs" in req.url) else None)
            try:
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Queue draft guest")
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').first.click()
                opener = page.locator("#openUploadEntry")
                dialog = page.locator("#queueAddDialog")
                clear = page.locator("#clearUploadSelection")
                expect(page.locator('#queue [data-queue-id="accepted"]')).to_be_visible()
                expect(clear).to_be_hidden()
                opener.click()
                expect(dialog).to_be_visible()
                groups = dialog.locator(".queue-add-option")
                expect(groups).to_have_count(2)
                for group, choice, help_id in ((groups.nth(0), "queueAddNext", "queueAddFilesHelp"),
                                               (groups.nth(1), "openLinkAcquisition", "queueAddLinkHelp")):
                    expect(group.locator("#" + choice)).to_be_visible()
                    expect(group.locator("#" + help_id)).to_be_visible()
                    assert group.evaluate("""el => {
                      const rect=el.getBoundingClientRect(), style=getComputedStyle(el);
                      const children=[...el.children].map(c=>c.getBoundingClientRect());
                      return style.borderTopStyle!=='none' && rect.left>=0 && rect.right<=innerWidth+1 &&
                        children.every(c=>c.left>=rect.left-1 && c.right<=rect.right+1) &&
                        children[0].height>=44 && children[0].bottom<=children[1].top+1;
                    }""")
                assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                if width >= 1440:
                    assert dialog.evaluate("""el => {
                      const box=el.getBoundingClientRect(), groups=el.querySelectorAll('.queue-add-option');
                      const a=groups[0].getBoundingClientRect(), b=groups[1].getBoundingClientRect();
                      return box.width>=900 && box.height<box.width/2 &&
                        Math.abs(a.top-b.top)<=1 && a.right<=b.left;
                    }""")
                page.locator("#openLinkAcquisition").click()
                link = page.locator("#linkInput")
                expect(link).to_be_visible()
                assert page.locator("#linkAcquisition").evaluate("""el => {
                  const box=el.getBoundingClientRect(), parent=el.parentElement.getBoundingClientRect();
                  const field=el.querySelector('#linkInput').getBoundingClientRect();
                  const submit=el.querySelector('#linkSubmit').getBoundingClientRect();
                  return box.width>=parent.width*.94 && box.right<=innerWidth+1 &&
                    field.height>=44 && submit.height>=44 && el.scrollWidth<=el.clientWidth+1 &&
                    (innerWidth>=1440 ? Math.abs(field.top-submit.top)<=1 && field.right<=submit.left :
                      field.bottom<=submit.top+1);
                }""")
                link.fill("https://youtu.be/abcdefghijk")
                dismiss = page.locator("#linkDismiss")
                expect(dismiss).to_be_visible()
                assert dismiss.bounding_box()["height"] >= 44
                dismiss.click()
                expect(page.locator("#linkAcquisition")).to_be_hidden()
                expect(opener).to_be_focused()
                assert page.evaluate("location.hash") == "#queuePanel"
                expect(page.locator("#openLinkAcquisition")).to_have_attribute("aria-expanded", "false")
                opener.click()
                page.locator("#openLinkAcquisition").click()
                expect(link).to_be_visible()
                expect(link).to_have_value("https://youtu.be/abcdefghijk")
                picker = page.locator("#videoFile")
                picker.set_input_files({"name": "draft.mp4", "mimeType": "video/mp4",
                                        "buffer": b"review only"})
                expect(clear).to_be_visible()
                expect(clear).to_be_enabled()
                assert clear.bounding_box()["height"] >= 44
                page.locator("#uploadQueue").uncheck()
                expect(page.locator("#uploadButton")).to_have_text("Upload and cast")
                clear.click()
                expect(clear).to_be_hidden()
                expect(opener).to_be_focused()
                expect(page.locator("#uploadCard")).to_have_attribute("data-review", "idle")
                expect(page.locator("#uploadButton")).to_be_disabled()
                expect(page.locator("#uploadQueue")).to_be_checked()
                expect(link).to_have_value("https://youtu.be/abcdefghijk")
                expect(page.locator("#queueFeedback")).to_contain_text("Nothing was sent")
                expect(page.locator('#queue [data-queue-id="accepted"]')).to_be_visible()
                expect(page.locator("#queue [data-incoming-id]")).to_have_count(0)
                assert picker.evaluate("el => el.files.length") == 0
                # Clear also works for an invalid file, then the normal chooser can start again.
                picker.set_input_files({"name": "invalid.txt", "mimeType": "text/plain", "buffer": b"x"})
                expect(page.locator("#uploadButton")).to_be_disabled()
                expect(clear).to_be_visible()
                clear.click()
                expect(clear).to_be_hidden()
                opener.click()
                with page.expect_file_chooser() as chosen:
                    page.locator("#queueAddNext").click()
                chosen.value.set_files({"name": "new.mp4", "mimeType": "video/mp4", "buffer": b"x"})
                expect(page.locator("#uploadSelectionSummary")).to_contain_text("new.mp4")
                expect(page.locator("#uploadButton")).to_be_enabled()
                expect(page.locator("#uploadQueue")).to_be_checked()
                assert not mutations, mutations
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            finally:
                context.close()
                browser.close()
    finally:
        rig.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_whole_bar_drags_and_clicking_across_rows_does_not_miss():
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/private/song{i}.mp3" for i in range(5)])
    rig.host_obj.now_playing = "/private/current-film.mkv"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
            page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
            page.locator("#name").fill("Sam")
            page.locator("#loginForm button").click()
            page.locator('nav a[href="#queuePanel"]').click()
            rows = page.locator("#queue [data-queue-id]")
            rows.nth(4).wait_for()

            def order():
                return rows.locator("strong").all_text_contents()

            # An action on row 1, then one on row 4: the second click must land.
            first = order()
            rows.nth(0).locator('[data-queue-action="move-later"]').click()
            page.wait_for_function("name => document.querySelectorAll('#queue [data-queue-id] strong')[1].textContent === name", arg=first[0])
            before = order()
            rows.nth(3).locator('[data-queue-action="move-earlier"]').click(timeout=5000)
            page.wait_for_function("name => document.querySelectorAll('#queue [data-queue-id] strong')[2].textContent === name", arg=before[3])

            # Drag from an empty part of the bar (not the title or the grip), hover-expanded.
            before = order()
            # A real pointer: rest on the bar until it has opened, press there, and drag.
            box = rows.nth(3).bounding_box()
            title = rows.nth(3).locator("strong").bounding_box()
            x, y = title["x"] + title["width"] + 60, box["y"] + box["height"] / 2
            page.mouse.move(x, y)
            rows.nth(3).locator(".queue-row-inspect").wait_for(state="visible")
            assert page.evaluate("([x,y])=>{const e=document.elementFromPoint(x,y);return !e.closest('strong,button,input,.queue-position')&&e.closest('[data-queue-id] strong,[data-queue-id]').querySelector('strong').textContent}", [x, y]) == before[3]
            page.mouse.down()
            page.mouse.move(x, y - 12, steps=4)
            target = rows.nth(1).bounding_box()
            page.mouse.move(x, target["y"] + target["height"] / 2, steps=10)
            page.mouse.up()
            page.wait_for_function("name => document.querySelectorAll('#queue [data-queue-id] strong')[1].textContent === name", arg=before[3])
        finally:
            browser.close()


def _reorder_page(browser, rig, width, touch=False):
    page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block",
                            has_touch=touch, is_mobile=touch)
    page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
    page.locator("#name").fill("Mover")
    page.locator("#loginForm button").click()
    page.locator('nav a[href="#queuePanel"]').first.click()
    page.locator("#queue [data-queue-id]").nth(5).wait_for()
    return page


def _centre(locator):
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def _wait_order(rig, expected):
    deadline = time.monotonic() + 10
    while rig.host_obj.queue != expected and time.monotonic() < deadline:
        time.sleep(0.05)
    assert rig.host_obj.queue == expected


def _touch(session, kind, x=None, y=None):
    points = [] if x is None else [{"x": x, "y": y}]
    session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_dragging_in_a_long_queue_has_no_long_task():
    """Issues 9370 and 10333: no task over 50 ms while dragging through 200 items as the room updates."""
    from playwright.sync_api import sync_playwright

    rig = _RealQueueRig([f"/private/song{i}.mp3" for i in range(200)])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = _reorder_page(browser, rig, 1280)
            x, y = _centre(page.locator("#queue [data-queue-id]").nth(1).locator(".queue-position"))
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x, y + 10, steps=3)
            page.wait_for_function("() => document.querySelector('#queue').dataset.dragging === 'true'")
            page.evaluate("""() => { window.longTasks = []; new PerformanceObserver(list =>
                window.longTasks.push(...list.getEntries().map(e => e.duration))).observe({type: 'longtask'}) }""")
            for step in range(1, 30):
                # What a room update does: rewrite one connected label.
                page.evaluate("step => { document.getElementById('nowDetails').textContent = 'Update ' + step }", step)
                page.mouse.move(x, y + step * 12)
            page.wait_for_timeout(300)
            assert page.locator("#queue").get_attribute("data-dragging") == "true"
            worst = max(page.evaluate("window.longTasks"), default=0)
            page.keyboard.press("Escape")
            page.mouse.up()
            assert worst <= 50, worst
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("pointer", ("mouse", "touch", "keyboard"))
def test_row_five_moves_to_position_two_with_every_pointer(pointer):
    """Issue 9370: Up Next reorders by mouse, by touch at 375 px and by keyboard alone."""
    from playwright.sync_api import sync_playwright

    paths = [f"/private/song{i}.mp3" for i in range(6)]
    rig = _RealQueueRig(list(paths))
    expected = [paths[i] for i in (0, 4, 1, 2, 3, 5)]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = _reorder_page(browser, rig, 375 if pointer == "touch" else 1280, pointer == "touch")
            rows = page.locator("#queue [data-queue-id]")
            handle = rows.nth(4).locator(".queue-position")
            if pointer == "keyboard":
                handle.focus()
                page.keyboard.press("Space")
                assert "Position 5 of 6." in page.locator("#queueFeedback").inner_text()
                for _ in range(3):
                    page.keyboard.press("ArrowUp")
                assert page.locator("#queueFeedback").inner_text() == "Moved to position 2 of 6."
                page.keyboard.press("Enter")
            elif pointer == "mouse":
                page.mouse.move(*_centre(handle))
                page.mouse.down()
                x, y = _centre(handle)
                page.mouse.move(x, y - 10, steps=3)
                page.mouse.move(*_centre(rows.nth(1).locator(".queue-position")), steps=8)
                page.mouse.up()
            else:
                session = page.context.new_cdp_session(page)
                rows.nth(2).evaluate("row => row.scrollIntoView({block:'center'})")
                start, box = handle.bounding_box(), rows.nth(1).bounding_box()
                x = start["x"] + start["width"] / 2
                _touch(session, "touchStart", x, start["y"] + start["height"] / 2)
                page.wait_for_function("() => document.querySelector('#queue').dataset.dragging === 'true'")
                box = rows.nth(1).bounding_box()
                _touch(session, "touchMove", x, box["y"] + box["height"] / 2)
                _touch(session, "touchEnd")
            _wait_order(rig, expected)
        finally:
            browser.close()


ORDER = "() => [...document.querySelectorAll('#queue [data-queue-id]')].map(row => row.dataset.queueId)"


def _lift_row(page, source, target):
    """Pick a row up with the mouse and hold it over another, without letting go."""
    rows = page.locator("#queue [data-queue-id]")
    handle = rows.nth(source).locator(".queue-position")
    for _ in range(10):  # the bar left behind closes as the pointer goes, which moves the others
        x, y = _centre(handle)
        page.mouse.move(x, y)
        page.evaluate(SETTLED)
        if (x, y) == _centre(handle):
            break
    page.mouse.down()
    page.mouse.move(x, y + (10 if target > source else -10), steps=3)
    page.mouse.move(*_centre(rows.nth(target).locator(".queue-position")), steps=6)
    page.wait_for_function("at => document.querySelectorAll('#queue [data-queue-id]')[at]"
                           ".classList.contains('drag-target')", arg=target)


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("pointer", ("mouse", "keyboard"))
def test_a_drop_lands_beside_its_row_while_someone_else_edits(pointer):
    """Issue 9371: B removes row 1 and a new row arrives while A is dragging row 6 above row 2."""
    from playwright.sync_api import sync_playwright

    from cast_portal_queue import portal_queue_id

    paths = [f"/private/song{i}.mp3" for i in range(7)]
    rig = _RealQueueRig(list(paths))
    ids = [portal_queue_id(path) for path in paths]
    new = "/private/new.mp3"
    expected = [new] + [paths[i] for i in (5, 1, 2, 3, 4, 6)]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            ann, ben = _reorder_page(browser, rig, 1280), _reorder_page(browser, rig, 1280)
            if pointer == "mouse":
                _lift_row(ann, 5, 1)
            else:
                ann.locator("#queue [data-queue-id]").nth(5).locator(".queue-position").focus()
                ann.keyboard.press("Space")
                for _ in range(4):
                    ann.keyboard.press("ArrowUp")
            ben.on("dialog", lambda dialog: dialog.accept())
            ben.locator("#queue [data-queue-id]").nth(0).locator('[data-queue-action="remove"]').click()
            ben.wait_for_function("id => !document.querySelector(`#queue [data-queue-id=\"${id}\"]`)", arg=ids[0])
            rig.host_obj.queue.insert(0, new)
            for page in (ann, ben):
                page.wait_for_function("([gone, came]) => { const at = id => document.querySelector("
                                       "`#queue [data-queue-id=\"${id}\"]`); return !at(gone) && at(came) }",
                                       arg=[ids[0], portal_queue_id(new)])
            assert ann.locator("#queue").get_attribute("data-dragging") == "true", "the drag was cancelled"
            assert ann.locator("#queue .drag-target").get_attribute("data-queue-id") == ids[1]
            if pointer == "mouse":
                ann.mouse.up()
            else:
                ann.keyboard.press("Enter")
            _wait_order(rig, expected)
            shown = [portal_queue_id(path) for path in expected]
            for page in (ann, ben):
                page.wait_for_function(f"order => JSON.stringify(({ORDER})()) === JSON.stringify(order)", arg=shown)
            moves = [payload for action, payload in rig.calls if action == "queue_move"]
            assert len(moves) == 1 and moves[0]["before_id"] == ids[1]
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_a_dropped_row_rests_at_once_however_slow_the_room_is():
    """Issue 9371: median drop-to-rest under 50 ms, each time before the room has answered."""
    from playwright.sync_api import sync_playwright

    paths = [f"/private/song{i}.mp3" for i in range(6)]
    rig = _RealQueueRig(list(paths))
    answer = rig.server.dispatch
    rested = threading.Event()

    def slow(action, payload):
        if action == "queue_move":
            rested.wait(10)  # the room answers only once the row has been seen at rest
        return answer(action, payload)

    rig.server.dispatch = slow
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = _reorder_page(browser, rig, 1280)
            page.evaluate("""() => {
                window.rests = [];
                document.addEventListener('pointerup', () => {
                    const row = document.querySelector('#queue .drag-lifted'), began = performance.now();
                    if (!row) return;
                    const place = () => [...document.querySelectorAll('#queue [data-queue-id]')].indexOf(row);
                    const from = place();
                    const look = () => {
                        const still = getComputedStyle(row).transform === 'none' && !row.getAnimations().length;
                        if (place() !== from && still)
                            rests.push({ms: performance.now() - began, pending: row.getAttribute('aria-busy')});
                        else requestAnimationFrame(look);
                    };
                    requestAnimationFrame(look);
                }, true);
            }""")
            for turn in range(7):
                rested.clear()
                _lift_row(page, 4, 1)
                page.mouse.up()
                page.wait_for_function("count => rests.length === count", arg=turn + 1)
                rested.set()
                page.wait_for_function("() => !document.querySelector('#queue [aria-busy=true]')")
            rests = page.evaluate("rests")
            assert all(rest["pending"] == "true" for rest in rests), rests  # before any acknowledgement
            assert sorted(rest["ms"] for rest in rests)[3] < 50, rests
        finally:
            rested.set()
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_a_refused_or_unanswered_drop_goes_back_and_says_why():
    from playwright.sync_api import sync_playwright

    import portal_queue_http

    paths = [f"/private/song{i}.mp3" for i in range(6)]
    rig = _RealQueueRig(list(paths))
    link = {"action": True, "stale": None}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = _reorder_page(browser, rig, 1280)

            def gate(route):
                url = route.request.url
                if link["stale"] and "/api/status" in url:
                    route.fulfill(content_type="application/json", body=link["stale"])
                elif ("/api/action" in url and not link["action"]) or (link["stale"] and "/api/events" in url):
                    route.abort()
                else:
                    route.continue_()

            page.route("**/api/**", gate)
            before = page.evaluate(ORDER)
            # No answer at all.
            link["action"] = False
            _lift_row(page, 4, 1)
            page.mouse.up()
            page.locator("#queueFeedback").filter(has_text="went back because the room did not confirm").wait_for()
            assert page.evaluate(ORDER) == before and rig.host_obj.queue == paths
            assert page.locator("#queue [aria-busy=true]").count() == 0
            # Every row around the drop has gone, and this page has not heard yet.
            link["action"] = True
            link["stale"] = page.evaluate("async () => (await fetch('/api/status')).text()")
            page.evaluate("roomEvents.stop()")
            page.evaluate(SETTLED)
            _lift_row(page, 4, 1)
            rig.host_obj.queue[:] = paths[3:]
            page.mouse.up()
            page.locator("#queueFeedback").filter(has_text=portal_queue_http.MOVE_KEPT_PLACE).wait_for()
            assert page.evaluate(ORDER) == before and rig.host_obj.queue == paths[3:]
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_cancelled_and_swiped_gestures_move_nothing():
    """Escape and pointer cancel send no command; a swipe off the handle scrolls the page."""
    from playwright.sync_api import sync_playwright

    paths = [f"/private/song{i}.mp3" for i in range(20)]
    rig = _RealQueueRig(list(paths))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = _reorder_page(browser, rig, 375, touch=True)
            rows = page.locator("#queue [data-queue-id]")
            session = page.context.new_cdp_session(page)
            rows.nth(4).evaluate("row => row.scrollIntoView({block:'center'})")
            x, y = _centre(rows.nth(4).locator("strong"))
            before = page.evaluate("scrollY")
            # Input.synthesizeScrollGesture does nothing in headless Chromium, so swipe by hand.
            _touch(session, "touchStart", x, y)
            for step in range(1, 12):
                _touch(session, "touchMove", x, y - step * 20)
                page.evaluate("() => new Promise(requestAnimationFrame)")  # one painted frame
            _touch(session, "touchEnd")
            page.wait_for_function("y => scrollY > y", arg=before)
            assert page.locator("#queue").get_attribute("data-dragging") is None
            handle = rows.nth(4).locator(".queue-position")
            handle.focus()
            page.keyboard.press("Space")
            page.keyboard.press("ArrowUp")
            page.keyboard.press("Escape")
            assert page.locator("#queueFeedback").inner_text() == "Cancelled."
            x, y = _centre(handle)
            _touch(session, "touchStart", x, y)
            page.wait_for_function("() => document.querySelector('#queue').dataset.dragging === 'true'")
            _touch(session, "touchMove", x, y - 80)
            _touch(session, "touchCancel")
            page.wait_for_function("() => !document.querySelector('#queue').dataset.dragging")
            assert page.locator("#queue .drag-lifted, #queue .drag-target").count() == 0
            assert not [action for action, _ in rig.calls if action == "queue_move"]
            assert rig.host_obj.queue == paths
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_phone_bars_rest_thin_and_a_tap_opens_one_without_moving_it():
    """Issue 7791: thin at 375 px; a tap opens one bar, and every button under a finger lands."""
    from playwright.sync_api import sync_playwright, expect

    paths = [f"/private/song{i}.mp3" for i in range(6)]
    paths[2] = "/private/A very long title that cannot fit on one phone line at all.mp3"
    rig = _RealQueueRig(list(paths))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = _reorder_page(browser, rig, 375, touch=True)
            rows = page.locator("#queue [data-queue-id]")
            assert max(row.bounding_box()["height"] for row in rows.all()) <= 76
            expect(page.locator("#queue [data-queue-action]:visible")).to_have_count(0)

            def open_bar(index):
                row = rows.nth(index)
                row.locator("strong").scroll_into_view_if_needed()
                # Read the top at the press itself: tap() may scroll the page first.
                row.evaluate("""el => el.addEventListener('pointerdown',
                    () => { window.pressedTop = el.getBoundingClientRect().top }, {once: true})""")
                row.locator("strong").tap()
                expect(row.locator(".queue-actions")).to_be_visible()
                top = page.evaluate("window.pressedTop")
                # A page already scrolled to its top cannot scroll further to make up the difference.
                assert abs(row.bounding_box()["y"] - top) <= 1 or page.evaluate("scrollY") == 0, \
                    "the tapped bar stays under the finger"
                expect(page.locator("#queue [data-queue-id][data-open]")).to_have_count(1)

            # A stuck touch hover must not keep a long title unwrapped after its bar closes.
            long_bar = rows.nth(2)
            rest = long_bar.bounding_box()["height"]
            long_bar.locator(".queue-select").tap()
            assert abs(long_bar.bounding_box()["height"] - rest) <= 1
            open_bar(2)
            long_bar.locator("strong").tap()
            expect(long_bar.locator(".queue-actions")).to_be_hidden()
            assert abs(long_bar.bounding_box()["height"] - rest) <= 1
            # Open a bar, then one below it: the one above closes and the tapped one holds still.
            open_bar(1)
            open_bar(3)
            rows.nth(3).locator('[data-queue-action="move-earlier"]').tap()
            _wait_order(rig, [paths[i] for i in (0, 1, 3, 2, 4, 5)])
            expect(rows.nth(2).locator("strong")).to_contain_text("song3")  # repainted
            open_bar(4)
            open_bar(1)
            rows.nth(1).locator('[data-queue-action="move-later"]').tap()
            _wait_order(rig, [paths[i] for i in (0, 3, 1, 2, 4, 5)])
            expect(rows.nth(2).locator("strong")).to_contain_text("song1")  # repainted
            # Tapping the open bar again closes it.
            page.locator("#queue [data-queue-id][data-open] strong").tap()
            expect(page.locator("#queue [data-queue-action]:visible")).to_have_count(0)
        finally:
            browser.close()


@pytest.mark.skipif(not OPT_IN, reason="explicit opt-in: installed Playwright Chromium")
def test_every_phone_queue_row_rests_at_the_same_height_whatever_its_source():
    """Issue 7791: artwork must not push a YouTube row's state label onto a third line."""
    from playwright.sync_api import sync_playwright

    facts = {"media_kind": "video", "duration": 312, "contributor": "Ann"}
    rig = PortalRig(queue=[
        {**facts, "id": "a00000000001", "title": "Harbour at Dawn (1958)", "source_kind": "library"},
        {**facts, "id": "a00000000002", "title": "Garden party clip.mp4", "source_kind": "upload"},
        {**facts, "id": "a00000000003", "title": "How to fold a paper boat in five minutes",
         "source_kind": "youtube", "channel": "Example Crafts", "thumbnail": "0123456789abcdef"},
        {**facts, "id": "a00000000004", "title": "Paper Moons (2019)", "source_kind": "link"},
        {**facts, "id": "a00000000005", "title": "Not fetched yet", "source_kind": "youtube"},
    ])
    rig.server.pin_required = False
    picture = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="36"><rect width="64" height="36"/></svg>'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844}, service_workers="block",
                                        has_touch=True, is_mobile=True)
                page.route("**/api/link-jobs/thumbnail*",
                           lambda route: route.fulfill(content_type="image/svg+xml", body=picture))
                page.goto(f"http://{rig.host}/", wait_until="domcontentloaded")
                page.locator("#name").fill("Phone")
                page.locator("#loginForm button").click()
                page.locator('nav a[href="#queuePanel"]').first.click()
                page.wait_for_function("() => document.querySelector('#queue .queue-thumbnail')?.naturalWidth > 0")
                page.evaluate(SETTLED)
                rows = page.evaluate("""() => [...document.querySelectorAll('#queue [data-queue-id]')].map(row => {
                    const box = node => node.getBoundingClientRect(), title = box(row.querySelector('strong')),
                          chip = box(row.querySelector('.chip'));
                    return {id: row.dataset.queueId, height: Math.round(box(row).height), title: title.width,
                            chipBesideTitle: chip.left >= title.right && chip.top < title.bottom,
                            chipInset: Math.round(box(row).right - chip.right)};
                })""")
                assert len(rows) == 5
                assert len({row["height"] for row in rows}) == 1 and rows[0]["height"] <= 60, rows
                assert all(row["chipBesideTitle"] for row in rows), rows
                assert len({row["chipInset"] for row in rows}) == 1, rows
                assert min(row["title"] for row in rows) >= 90, rows  # the first words of a title still show
                # Opened, the title has the width beside the picture to itself and the label goes below it.
                row = page.locator('#queue [data-queue-id="a00000000003"]')
                row.locator("strong").tap()
                page.wait_for_function("e => e.dataset.open !== undefined", arg=row.element_handle())
                title, chip = row.locator("strong").bounding_box(), row.locator(".chip").bounding_box()
                assert title["width"] >= 150 and chip["y"] >= title["y"] + title["height"], (title, chip)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            finally:
                browser.close()
    finally:
        rig.close()
