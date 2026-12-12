"""The journey harness fails a page that logs console errors (#6411).

A page can log ``console.error`` (an unhandled rejection handler, a failed render) without
raising ``pageerror``; every journey ending in ``assert_clean`` must catch it.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


def test_assert_clean_fails_on_console_error_but_not_on_info_or_failed_resource_logs():
    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Console", (1280, 900))
            page = guest.page
            page.evaluate("() => { console.log('info'); console.warn('warn'); }")
            # 404: logged by Chromium itself; awaiting the response and a frame replaces a fixed sleep
            assert page.evaluate("() => fetch('/missing-resource').then(r => r.status)") == 404
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => done()))")
            assert guest.console_errors == []
            page.evaluate("() => console.error('render exploded')")
            page.wait_for_function("() => true")
            with pytest.raises(AssertionError, match="render exploded"):
                guest.assert_clean()
    finally:
        room.close()
