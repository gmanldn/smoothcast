"""wait_until must keep sync Playwright servicing page events (#6099).

A page's confirm dialog (Play to Device) is delivered only while some Playwright call
runs. A bare time.sleep in wait_until left the dialog unanswered, so the page never sent
the command and the journey timed out waiting for the host.
"""
import pytest

import browser_journeys as bj


class FakePage:
    def __init__(self, closed=False):
        self.pumped = 0
        self._closed = closed

    def is_closed(self):
        return self._closed

    def wait_for_timeout(self, ms):
        self.pumped += 1


@pytest.fixture(autouse=True)
def _clean_registry():
    bj._LIVE_PAGES.clear()
    yield
    bj._LIVE_PAGES.clear()


def test_wait_until_pumps_a_live_guest_page_by_default():
    page = FakePage()
    bj._LIVE_PAGES.append(page)
    ticks = []

    def predicate():
        ticks.append(1)
        return page.pumped >= 2

    bj.wait_until(predicate, "an event the page must deliver", timeout=2.0)
    assert page.pumped >= 2


def test_wait_until_ignores_closed_pages_and_still_works_without_any():
    bj._LIVE_PAGES.append(FakePage(closed=True))
    state = {"n": 0}

    def predicate():
        state["n"] += 1
        return state["n"] > 2

    bj.wait_until(predicate, "plain host state", timeout=2.0)
    assert bj._LIVE_PAGES[0].pumped == 0
