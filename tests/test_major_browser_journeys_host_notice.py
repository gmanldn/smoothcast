"""#2094 host start-up notice in a real headless browser: set-aside data files.

The desktop told the user once, in its error banner, when a damaged or
newer-schema data file was set aside (``error_banner_ui.announce_store_notice`` on the desktop). The room page
must show the same catalogued banner to the host. Run through
``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

from unittest import mock

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


def _asked(response) -> bool:
    request = response.request
    return (request.method == "POST" and response.url.endswith("/api/update")
            and '"store_notice"' in (request.post_data or ""))


def _reload_and_ask(page):
    """Reload and return the new document's answer. The old document may still have an ask in
    flight, and a reply to that one has no readable body after the navigation (#9291)."""
    fresh = []

    def navigated(frame):
        if frame == page.main_frame:
            page.on("request", lambda request: fresh.append(request))

    page.once("framenavigated", navigated)
    with page.expect_response(lambda r: r.request in fresh and _asked(r), timeout=15000) as answer:
        page.reload(wait_until="domcontentloaded")
    return answer.value


def test_host_sees_the_set_aside_banner_and_dismissal_holds_on_reload():
    import store
    room = Room([])
    try:
        with mock.patch.object(store, "QUARANTINED", ["room-settings.json"]), \
                mock.patch.object(store, "FUTURE_SET_ASIDE", []), chromium() as browser:
            host = Guest(browser, room, "Host", (390, 844))
            page = host.page
            banner = page.locator("#hostStoreNotice")
            banner.wait_for(state="visible", timeout=8000)
            assert "room-settings.json" in page.locator("#hostStoreNoticeMessage").inner_text()
            assert page.locator("#hostStoreNoticeCode").inner_text() == "app.store_corrupt_set_aside"
            assert page.locator("#hostStoreNoticeSteps li").count() >= 1
            # It sits at the top of the room, not inside the Settings pane.
            assert page.evaluate("!document.getElementById('advancedPanel')"
                                 ".contains(document.getElementById('hostStoreNotice'))")
            page.locator("#hostStoreNoticeDismiss").click()
            banner.wait_for(state="hidden", timeout=8000)
            with page.expect_response(_asked, timeout=15000) as answer:
                page.reload(wait_until="domcontentloaded")
            assert answer.value.json()["notice"]["code"] == "app.store_corrupt_set_aside"
            page.wait_for_timeout(300)  # let the page apply the answer it just received
            assert banner.is_hidden(), "a dismissed notice must stay dismissed in this tab"
            host.assert_clean()
    finally:
        room.close()


def test_no_banner_when_nothing_was_set_aside():
    import store
    room = Room([])
    try:
        with mock.patch.object(store, "QUARANTINED", []), \
                mock.patch.object(store, "FUTURE_SET_ASIDE", []), chromium() as browser:
            host = Guest(browser, room, "Host", (1280, 900))
            assert _reload_and_ask(host.page).json() == {"ok": True, "notice": None}
            host.page.wait_for_timeout(300)
            assert host.page.locator("#hostStoreNotice").is_hidden()
            host.assert_clean()
    finally:
        room.close()
