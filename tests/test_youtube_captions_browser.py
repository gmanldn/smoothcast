"""#9530 the room page offers explicit YouTube captions on and off; no receiver."""
from __future__ import annotations

import threading

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


@pytest.mark.parametrize("held,behind", [(False, False), (True, False), (False, True)],
                         ids=["answered", "pressed_while_pending", "status_behind"])
def test_captions_on_and_off_send_an_explicit_value(held, behind):
    release = threading.Event()
    room = Room(["/fixture/film.mp4"])
    app, sent = room.app, []
    app.now_playing, app.state = app.queue[0], "PLAYING"
    status, dispatch = app.status, app.dispatch
    # status_behind: the room status still names the session from before our press.
    frozen = {key: status()[key] for key in ("session_id", "revision")} if behind else {}
    app.status = lambda: {**status(), "can_set_captions": True, "can_toggle_subtitles": True, **frozen}

    def record(action, payload):
        if action == "subtitle_toggle":
            sent.append(payload.get("value"))
            if held and payload.get("value") is True:
                assert release.wait(10)
            # The journey host models no receiver; the message names the value it got.
            return f"Captions value {payload.get('value')} requested."
        return dispatch(action, payload)

    room.server.dispatch = record
    try:
        with chromium() as browser:
            from playwright.sync_api import expect
            guest = Guest(browser, room, "Ann", (390, 844))
            page = guest.page
            page.locator("#subtitlesOpen").click()
            expect(page.locator("#subtitlesToggle")).to_be_hidden()
            if held:  # #9530: Off pressed while On is unanswered must still be sent
                page.locator("#captionsOn").click()
                page.locator("#captionsOff").click()
                expect(page.locator("#subtitleFeedback")).to_have_text("Captions off will be sent next.")
                release.set()
                expect(page.locator("#subtitleFeedback")).to_have_text("Captions value False requested.")
                assert sent == [True, False], sent
                guest.assert_clean()
                return
            presses = [(True, "#captionsOn"), (False, "#captionsOff")]
            if behind:  # a third press: every one of our own sessions stays usable
                presses.append((True, "#captionsOn"))
            for wanted, button in presses:
                page.locator(button).click()
                expect(page.locator("#subtitleFeedback")).to_have_text(f"Captions value {wanted} requested.")
                assert sent[-1] is wanted, sent
            guest.assert_clean()
    finally:
        release.set()
        room.close()
