"""#3062/#3579 acceptance: one-click cast recovery in a real browser against the served
daemon (``sc_core_daemon``), as a web-only user.

The fake TV refuses the first LOAD -> the room offers "Try again" -> the TV is fine again
and pressing it plays the item -> pressing the same (spent) offer again is refused with
409, once, by the room. Reuses the daemon journey rig; opt-in with SMOOTHCAST_BROWSER_SMOKE=1.
Convert and try-another-receiver are not offered by the daemon yet (see #3062).
"""
from __future__ import annotations

import os

import pytest

from test_web_journey_daemon import FAKE_DEFAULT, LOAD_WAIT, go, join, journey, until  # noqa: F401 - fixture
import headless_e2e as e2e  # noqa: E402 - scripts/ is on sys.path after the import above

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                                 reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")]

REFUSAL = "The fake TV refused this LOAD"


def _offer(page) -> dict:
    return page.evaluate("""() => { const b = document.getElementById('recoverCast');
      return {shown: !!b && !b.hidden && !b.disabled, label: b ? b.textContent : '',
              token: b ? b.dataset.token : ''}; }""")


def test_failed_cast_offers_one_click_try_again_that_recovers_once(journey):  # noqa: F811
    j = journey
    j.receiver.error_command("LOAD", REFUSAL)
    ctx = j.browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
    host = j.open_page(ctx, "host")
    join(host, j.origin, e2e.PIN, "Host")

    # Share the music folder so there is something to play (as the daemon journey does).
    go(host, "Settings")
    # Settings shows one section at a time; the folder controls live in "Library and folders".
    host.locator("#settingsJump .settings-jump-links a", has_text="Library and folders").click()
    host.locator("#hostLibraryAdd").click()
    host.locator("#hostFolderBrowser").wait_for(state="visible", timeout=10000)
    host.locator("#hostFolderEntries button", has_text="Music").first.click()
    until(lambda: host.locator("#hostFolderBrowserPath").inner_text().endswith("Music"), 10)
    host.locator("#hostFolderUse").click()
    go(host, "Media")
    assert until(lambda: "Alpha Song" in host.locator("#mediaList").inner_text(), 60, 1.0)
    host.locator("#mediaList button[aria-label='Add Alpha Song to Up Next']").click()

    # Play: the TV refuses the LOAD, and the room offers one-click recovery.
    go(host, "Live")
    play = host.locator('#homePanel [data-action="play_pause"]')
    assert until(play.is_enabled, 10), "Play stays disabled with Up Next queued"
    play.click()
    offer = until(lambda: (o := _offer(host))["shown"] and o, LOAD_WAIT, 1.0)
    assert offer, "a refused LOAD offered no recovery; idle hint: " + host.locator("#idleHint").inner_text()
    assert offer["label"] == "Try again", offer
    assert j.receiver._content_id in (FAKE_DEFAULT, None, ""), "the refused LOAD still reached the TV"
    spent = offer["token"]

    # The TV is fine again; one press recovers playback, and the offer goes away.
    with j.receiver._lock:
        j.receiver.command_errors.pop("LOAD", None)
    host.locator("#recoverCast").click()
    loaded = until(lambda: j.receiver._content_id != FAKE_DEFAULT and j.receiver._content_id, LOAD_WAIT, 1.0)
    assert loaded and ".m3u8" in loaded, "Try again never reached the TV"
    assert until(lambda: "Alpha" in host.locator("#title").inner_text(), 60, 1.0), "Live never showed Alpha playing"
    assert until(lambda: not _offer(host)["shown"], 10), "the spent offer is still shown"

    # The same offer pressed again (a stale tab, a double click): the room refuses it with 409.
    # A picture asked for as the track restarts is answered "media changed" (src/portal_cover_route.py).
    cover = "host POST /api/cover -> 409"
    assert set(j.problems) <= {cover}, j.problems
    with host.expect_response(lambda r: r.url.endswith("/api/action") and r.request.method == "POST",
                              timeout=15000) as reply:
        host.evaluate("""token => { const b = document.getElementById('recoverCast');
          b.dataset.token = token; b.hidden = false; b.disabled = false; b.click(); }""", spent)
    assert reply.value.status == 409, f"a spent recovery offer returned {reply.value.status}"
    assert [p for p in j.problems if p != cover] == ["host POST /api/action -> 409"], j.problems
    assert ".m3u8" in (j.receiver._content_id or ""), "the refused second press disturbed playback"
