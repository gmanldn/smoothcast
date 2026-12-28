"""Real headless-Chromium checks of the recent web controls (#2423, #2354, #2076).

Reuses the loopback room harness in ``browser_journeys``; no receiver, no GTK, no
desktop display, loopback only. Skips cleanly when Playwright or Chromium is missing.
Run: ``SMOOTHCAST_BROWSER_SMOKE=1 python3 -m pytest tests/test_web_controls_browser.py``.
Screenshots go to ``SMOOTHCAST_SHOT_DIR`` when set.
"""
from __future__ import annotations

import os
import pathlib
import re

import pytest
expect = pytest.importorskip("playwright.sync_api").expect

import ab_repeat
import browser_journeys
import ab_repeat_marks
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, RoomHost, chromium, wait_until
from portal_errors import PortalRequestError

SETTLED = "() => document.fonts.ready.then(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))))"  # fonts loaded + two frames: layout and transitions-start have run

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

TRACKS = ["/private/web-controls/a-rather-long-track-title-that-must-not-overflow-the-card.mp3"]
SHOTS = os.environ.get("SMOOTHCAST_SHOT_DIR")
TOKEN = 4242


class ControlsHost(RoomHost):
    """RoomHost plus the A-B loop, the one-click recovery offer and the update install block."""

    def __init__(self, paths):
        super().__init__(paths)
        self.repeat = ab_repeat.ABRepeat()
        self.offer = None
        self.recovered: list[int] = []
        self.takeover: dict = {}  # cast_takeover status fields (#8818)
        self.skip_marks: list = []  # chapter-named intro marks (#9330)
        self.skip_auto = False

    def dispatch(self, action, payload):
        if action == "ab_repeat":
            with self._lock:
                self.actions.append(action)
                outcome = ab_repeat_marks.apply(self.repeat, payload["op"], self.position, 600.0)
                if not outcome.ok:
                    raise PortalRequestError(409, outcome.message)
                self._changed()
                return outcome.message
        if action == "recover":
            with self._lock:
                self.actions.append(action)
                if payload.get("token") != (self.offer or {}).get("token"):
                    raise PortalRequestError(409, "That recovery option is no longer available")
                self.recovered.append(payload["token"])
                self.offer = None
                self._changed()
                return "Recovering"
        return super().dispatch(action, payload)

    def status(self):
        out = super().status()
        out["ab_repeat"] = ab_repeat_marks.view(self.repeat)
        out["cast_recovery"] = self.offer
        out.update(self.takeover)
        if self.skip_marks:
            out["skip_marks"], out["skip_auto"] = self.skip_marks, self.skip_auto
        return out


class _Runner:
    """Just enough of UpdateRunner for GET /api/update."""

    def snapshot(self):
        return {"state": "current", "message": "", "restart_scope": "none"}

    def check(self):
        return None


@pytest.fixture
def room(monkeypatch):
    monkeypatch.setattr(browser_journeys, "RoomHost", ControlsHost)
    r = Room(TRACKS)
    host = r.app
    host.now_playing, host.state, host.position = TRACKS[0], "PLAYING", 100.0
    yield r
    r.close()


def _shot(page, name):
    if SHOTS:
        pathlib.Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(pathlib.Path(SHOTS) / f"{name}.png"), full_page=True)


def test_skip_30_buttons_send_the_fenced_seek(room):
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("homePanel")
        g.page.locator("#title").filter(has_text="a-rather-long").wait_for(timeout=8000)
        g.page.locator("#npFine > summary").click()  # the 30 s buttons live in the Looper
        back, fwd = g.page.locator("#seekBackThirty"), g.page.locator("#seekForwardThirty")
        wait_until(fwd.is_enabled, "+30 s enabled", pump=g.page)
        expect(g.page.locator("#seek")).to_have_value(re.compile(r"^(9[7-9]|10[0-2])(\.|$)"), timeout=15000)
        fwd.click()
        wait_until(lambda: room.app.actions.count("seek") == 1, "a seek command on host",
                   timeout=15.0, pump=g.page)
        assert abs(room.app.position - 130.0) < 2.0, f"+30 s moved host to {room.app.position}"
        back.click()
        wait_until(lambda: room.app.actions.count("seek") == 2, "second seek command on host",
                   timeout=15.0, pump=g.page)
        assert abs(room.app.position - 100.0) < 2.0, f"-30 s moved host to {room.app.position}"
        assert room.app.actions.count("seek") == 2
        g.assert_clean()


INTRO = [{"kind": "intro", "label": "Skip intro", "start": 60.0, "end": 150.0}]


def test_skip_intro_shows_only_inside_the_intro_and_one_press_seeks_to_its_end(room):
    room.app.skip_marks = INTRO
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("homePanel")
        button = g.page.locator("#skipMark")
        expect(button).to_be_visible(timeout=8000)          # the room starts at 100 s, inside the intro
        expect(button).to_have_text("Skip intro")
        box = button.bounding_box()
        assert box["height"] >= 44 and box["x"] >= 0 and box["x"] + box["width"] <= 1280
        before = room.app.actions.count("seek")
        button.click()
        wait_until(lambda: room.app.actions.count("seek") == before + 1, "one seek on host",
                   timeout=15.0, pump=g.page)
        assert abs(room.app.position - 150.0) < 0.01, room.app.position
        expect(button).to_be_hidden(timeout=8000)           # past the intro: nothing left to skip
        assert room.app.actions.count("seek") == before + 1, "exactly one seek for one press"
        room.app.position = 20.0
        room.app._changed()
        expect(g.page.locator("#elapsed")).to_have_text(re.compile(r"^0:2\d$"), timeout=8000)
        expect(button).to_be_hidden()                       # before the intro: not offered either
        room.app.position = 61.0
        room.app._changed()
        expect(button).to_be_visible(timeout=8000)          # and offered again on the way back in
        assert room.app.actions.count("seek") == before + 1
        g.assert_clean()


def test_skip_intro_runs_by_itself_only_when_the_room_setting_is_on(room):
    room.app.skip_marks = INTRO
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (390, 844))
        g.open("homePanel")
        expect(g.page.locator("#skipMark")).to_be_visible(timeout=8000)
        overlap = g.page.evaluate("""() => {
          const b = document.getElementById('skipMark').getBoundingClientRect();
          return ['title', 'nowSummary', 'seek', 'seekBackTen'].filter(id => {
            const e = document.getElementById(id); if (!e || !e.getClientRects().length) return false;
            const range = document.createRange(); range.selectNodeContents(e);
            const r = id === 'title' || id === 'nowSummary' ? range.getBoundingClientRect() : e.getBoundingClientRect();
            return r.width && r.height && r.left < b.right && b.left < r.right && r.top < b.bottom && b.top < r.bottom;
          });
        }""")
        assert overlap == [], f"Skip intro covers {overlap} on a phone"
        # Pretend the button has been on screen for five seconds, then deliver a fresh status.
        aged = "() => { skipMarkSince = Date.now() - 5000; return skipMarkKey.length > 0; }"
        assert g.page.evaluate(aged) is True
        room.app.position = 110.0
        room.app._changed()
        expect(g.page.locator("#elapsed")).to_have_text(re.compile(r"^1:5\d$"), timeout=8000)
        assert room.app.actions.count("seek") == 0 and room.app.position == 110.0, "off by default"
        room.app.skip_auto = True
        room.app._changed()
        wait_until(lambda: room.app.actions.count("seek") == 1, "automatic skip", timeout=15.0, pump=g.page)
        assert abs(room.app.position - 150.0) < 0.01
        expect(g.page.locator("#skipMark")).to_be_hidden(timeout=8000)
        # Someone steps back into the same intro on purpose: it is offered, never skipped again.
        g.page.locator("#seekBackTen").click()
        wait_until(lambda: room.app.actions.count("seek") == 2, "the person's own seek", timeout=15.0, pump=g.page)
        back = room.app.position
        assert abs(back - 140.0) < 2.0, back                # the page estimates position between updates
        expect(g.page.locator("#skipMark")).to_be_visible(timeout=8000)
        assert g.page.evaluate(aged) is True
        room.app.volume = 55                                # the volume readout proves a fresh status landed
        room.app._changed()
        expect(g.page.locator("#volumeText")).to_have_text("55%", timeout=8000)
        expect(g.page.locator("#skipMark")).to_be_visible()
        assert room.app.actions.count("seek") == 2 and room.app.position == back, "once per intro"
        g.assert_clean()


def test_ab_loop_buttons_mark_and_clear(room):
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("homePanel")
        g.page.locator("#npFine > summary").click()  # the A-B loop lives in the Looper
        mark_a, mark_b, clear = (g.page.locator(i) for i in ("#abMarkA", "#abMarkB", "#abClear"))
        wait_until(mark_a.is_enabled, "Mark A enabled", pump=g.page)
        mark_a.click()
        wait_until(lambda: room.app.repeat.start == 100.0, "A marked on host", pump=g.page)
        room.app.position = 160.0
        wait_until(mark_b.is_enabled, "Mark B enabled", pump=g.page)
        mark_b.click()
        wait_until(lambda: room.app.repeat.end == 160.0, "B marked on host", pump=g.page)
        g.page.locator("#abMarkA").filter(has_text="A · ").wait_for(timeout=8000)
        g.page.locator("#abMarkB").filter(has_text="B · ").wait_for(timeout=8000)
        clear.click()
        wait_until(lambda: room.app.repeat.start is None and room.app.repeat.end is None,
                   "A-B cleared on host", pump=g.page)
        g.page.locator("#abMarkA").filter(has_text="Mark A").wait_for(timeout=8000)
        g.assert_clean()


def test_recovery_offer_renders_one_click_button_that_sends_the_token(room):
    room.app.offer = {"token": TOKEN, "kind": "retry", "label": "Try again", "reason": "",
                      "device": room.app.receiver}
    room.app._changed()
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("homePanel")
        button = g.page.locator("#recoverCast")
        button.wait_for(state="visible", timeout=8000)
        assert button.inner_text() == "Try again"
        assert g.page.locator("#castRecoverBtn").count() == 0, "exactly one recovery button"
        button.click()
        wait_until(lambda: room.app.recovered == [TOKEN], "recovery token on host", pump=g.page)
        button.wait_for(state="hidden", timeout=8000)
        g.assert_clean()


def test_takeover_countdown_ticks_locally_beside_the_failure_line(room):
    failure = "Bob: The receiver did not accept the media."
    # A 60 s wait published 30 s ago. The host only ever sends that, so any
    # value below 30 s shows both the age taken off and the page's own ticking.
    room.app.takeover = {"cast_takeover": {"waiting": "Sam", "failed": failure, "remembered": None},
                         "cast_takeover_in": 60.0, "snapshot_age_ms": 30000}
    room.app._changed()
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (390, 844))
        g.open("homePanel")
        line, failed = g.page.locator("#takeoverWaiting"), g.page.locator("#takeoverFailed")
        expect(line).to_have_text(re.compile(r"^Sam can take the TV in (1\d|2\d) s$"), timeout=15000)
        expect(failed).to_have_text(failure)
        expect(failed).to_be_visible()
        expect(g.page.locator("#takeoverAnnounce")).to_have_text("Sam is waiting for the TV")
        assert line.get_attribute("role") == "timer"  # ticks are not read out one by one
        _shot(g.page, "takeover-countdown")
        room.app.takeover = {"cast_takeover": None, "cast_takeover_in": None}
        room.app._changed()
        expect(line).to_be_hidden(timeout=15000)
        expect(failed).to_be_hidden()
        g.assert_clean()


@pytest.mark.parametrize("name,size", [("phone", (390, 844)), ("desktop", (1440, 900))])
def test_now_playing_card_and_timeline_fit_the_viewport(room, name, size):
    room.app.position = 123.456
    with chromium() as browser:
        g = Guest(browser, room, "Ann", size)
        g.open("homePanel")
        g.page.locator("#title").filter(has_text="a-rather-long").wait_for(timeout=8000)
        g.page.evaluate(SETTLED)
        _shot(g.page, f"now-playing-{name}")
        over = g.page.evaluate("""() => {
          const w = document.documentElement.clientWidth, bad = [];
          if (document.documentElement.scrollWidth > w) bad.push('page ' + document.documentElement.scrollWidth + '>' + w);
          for (const id of ['title', 'seek', 'playback', 'seekBackThirty', 'seekForwardThirty', 'state']) {
            const el = document.getElementById(id); if (!el) continue;
            const r = el.getBoundingClientRect();
            if (r.width && (r.right > w + 1 || r.left < -1)) bad.push(id + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
          } return bad; }""")
        assert not over, over
        g.assert_clean()


@pytest.mark.parametrize("width", [320, 1280])
def test_update_details_are_on_demand_and_never_move_the_room(room, width):
    class PendingRunner(_Runner):
        def snapshot(self):
            return {"state": "deferred", "message": "Waiting for playback.",
                    "target_version": "3.0.1", "auto_restart": True,
                    "needs_restart": True, "casting": True}

    room.server.update_runner = PendingRunner()
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (width, 900))
        g.open("homePanel")
        page = g.page
        button = page.locator("#updateBtn")
        tooltip = page.locator("#updateDetails")
        expect(button).to_have_attribute("aria-describedby", "updateDetails")
        assert tooltip.is_hidden()
        assert page.locator("#updateStatus").is_hidden()
        before = page.locator("#homePanel").bounding_box()
        button.hover(force=True)
        tooltip.wait_for(state="visible")
        assert tooltip.get_attribute("role") == "tooltip"
        assert "3.0.1" in tooltip.inner_text()
        assert "Waiting for playback" in tooltip.inner_text()
        assert "Installs and restarts by itself" in tooltip.inner_text()
        assert page.locator("#homePanel").bounding_box() == before
        bounds = tooltip.bounding_box()
        assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width + 1
        _shot(page, "update-tooltip")
        page.keyboard.press("Escape")
        assert tooltip.is_hidden()
        assert page.locator("#homePanel").bounding_box() == before



def test_first_run_card_lists_found_receivers_and_health_line(room):
    """Fresh room: the Get started card shows what discovery found and a health line (#709, #211).

    Rows follow the daemon contract (``receivers`` / ``receivers_scanning`` in status,
    ReceiverDirectory.view()); a fake host supplies them, no receiver is touched.
    """
    host = room.app
    host.now_playing, host.state, host.position = None, "IDLE", 0.0
    original = host.status

    def status():
        out = original()
        out.update({"receiver": "", "active": False, "queue": [], "queue_total": 0,
                    "receivers": [{"id": "k", "name": "Kitchen speaker", "selectable": True}],
                    "receivers_scanning": False})
        return out

    host.status = status
    host._changed()
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (1280, 900))
        g.open("homePanel")
        target = g.page.locator("#getStartedTarget")
        target.filter(has_text="Kitchen speaker").wait_for(state="visible", timeout=15000)
        assert target.locator("a", has_text="Add one by its IP address").count() == 1
        # Keyboard reachable: the link is a real focusable anchor.
        target.locator("a", has_text="Add one by its IP address").focus()
        assert g.page.evaluate("document.activeElement.textContent").startswith("Add one")


@pytest.mark.parametrize("size", [(390, 844), (1440, 900)])
def test_queue_has_visible_order_and_compact_header(room, size):
    room.app.queue.extend(["/private/web-controls/second.mp3",
                           "/private/web-controls/third.mp3"])
    room.app._changed()
    with chromium() as browser:
        g = Guest(browser, room, "Ann", size)
        g.open("queuePanel")
        rows = g.page.locator("#queue > [data-queue-id]")
        rows.nth(2).wait_for(timeout=8000)
        assert rows.locator(".queue-position").all_text_contents() == ["01", "02", "03"]
        assert rows.nth(0).get_attribute("aria-posinset") == "1"
        assert rows.nth(1).get_attribute("aria-posinset") == "2"
        assert g.page.locator("#queueHeading").text_content() == "Queue"
        assert g.page.locator("#queueHeading").evaluate(
            "(el) => el.classList.contains('pane-title') && el.offsetHeight > 14 && "
            "getComputedStyle(el).visibility === 'visible'"
        )
        assert g.page.locator("#queueAddToolbar #queueCount").count() == 1
        assert g.page.locator("#queue").evaluate(
            "(e) => !!(e.compareDocumentPosition(document.getElementById('selectVisibleQueue')) & 4)"
        )
        assert rows.nth(1).evaluate("(e) => parseFloat(getComputedStyle(e).borderTopWidth) > 0")
        assert rows.nth(1).locator(".queue-position").get_attribute("draggable") == "true"
        assert rows.nth(1).locator(".queue-position").get_attribute("data-queue-drag") == "1"
        assert rows.nth(1).locator(".chip").is_visible()
        for action, caption in (("move-earlier", "Move up"), ("move-later", "Move down"),
                                ("remove", "Remove")):
            button = rows.nth(1).locator(f'[data-queue-action="{action}"]')
            assert caption in button.inner_text()
            assert button.is_visible() and len(button.get_attribute("title")) > 25
        assert rows.first.locator('[data-queue-action="move-earlier"]').is_disabled()
        assert rows.last.locator('[data-queue-action="move-later"]').is_disabled()
        for ident in ("selectVisibleQueue", "clearQueue", "openUploadEntry", "openLinkAcquisition",
                      "openFindEntry", "uploadQueue", "cancelUpload"):
            assert len(g.page.locator("#" + ident).get_attribute("title")) > 25
        assert rows.nth(1).locator('[data-queue-action="play"]').is_visible()
        assert rows.nth(1).locator('[data-queue-action="next"]').is_visible()
        remove = rows.nth(1).locator('[data-queue-action="remove"]')
        assert remove.is_visible()
        assert rows.nth(1).locator(".queue-select").is_visible()
        # Check rendered colours, not just presence of a rule: later CSS must
        # never repaint the semantic removal controls with the blue palette.
        paint = """e => {
            const c = getComputedStyle(e);
            return [c.backgroundImage, c.color, c.borderTopColor];
        }"""
        for scheme in ("dark", "light"):
            g.page.emulate_media(color_scheme=scheme)
            for negative in (remove, g.page.locator("#clearQueue")):
                expect(negative).to_be_enabled()
                gradient, ink, outline = negative.evaluate(paint)
                assert "rgb(240, 165, 92)" in gradient
                assert "rgb(227, 147, 66)" in gradient
                assert ink == "rgb(43, 20, 8)"
                assert outline == "rgb(122, 53, 8)"
            for action in ("play", "next", "move-earlier"):
                assert "rgb(227, 147, 66)" not in rows.nth(1).locator(
                    f'[data-queue-action="{action}"]').evaluate(paint)[0]
        assert g.page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
        g.assert_clean()


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_queue_mesh_targets_signature_sweep_rendered(room, scheme):
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (390, 844))
        g.open("queuePanel")
        g.page.emulate_media(color_scheme=scheme)
        # Exercise paint independently of live mesh availability; the existing
        # showNetworkNavigation contract owns discovery and link visibility.
        paint = g.page.locator("#queueMeshLink").evaluate("""e => {
            const wasHidden = e.hidden;
            try {
                e.hidden = true;
                const hiddenDisplay = getComputedStyle(e).display;
                e.hidden = false;
                const c = getComputedStyle(e);
                return [hiddenDisplay, c.backgroundImage, c.color,
                        c.borderTopColor, e.getBoundingClientRect().height];
            } finally {
                e.hidden = wasHidden;
            }
        }""")
        assert paint[0] == "none"
        assert "rgb(36, 227, 237)" in paint[1]
        assert "rgb(80, 173, 255)" in paint[1]
        assert paint[2] == "rgb(7, 27, 45)"
        assert paint[3] == ("rgb(66, 166, 255)" if scheme == "dark" else "rgb(20, 105, 188)")
        assert paint[4] >= 44
        g.assert_clean()


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_queue_select_all_shown_signature_sweep_rendered(room, scheme):
    room.app.queue.extend(["/private/web-controls/second.mp3",
                           "/private/web-controls/third.mp3"])
    room.app._changed()
    with chromium() as browser:
        g = Guest(browser, room, "Ann", (390, 844))
        g.open("queuePanel")
        g.page.emulate_media(color_scheme=scheme)
        select = g.page.locator("#selectVisibleQueue")
        clear = g.page.locator("#clearQueueSelection")
        paint = """e => {
            const c = getComputedStyle(e);
            return [c.backgroundImage, c.color, c.borderTopColor,
                    c.backgroundColor, e.getBoundingClientRect().height];
        }"""

        def assert_primary():
            expect(select).to_be_enabled()
            gradient, ink, outline, _, height = select.evaluate(paint)
            assert "rgb(36, 227, 237)" in gradient
            assert "rgb(80, 173, 255)" in gradient
            assert ink == "rgb(7, 27, 45)"
            assert height >= 44

        assert_primary()
        select.click()
        expect(select).to_be_disabled()
        gradient, ink, _, fill, _ = select.evaluate(paint)
        assert gradient == "none"
        assert fill == "rgb(40, 93, 140)"
        assert ink == "rgb(244, 247, 251)"
        expect(clear).to_be_enabled()
        clear.click()
        assert_primary()
        g.assert_clean()
