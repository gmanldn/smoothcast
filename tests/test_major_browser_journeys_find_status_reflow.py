"""#9452: a status line that grows must not move the row being read, in a real headless browser.

The held sources and the reader's checks are those of the Find arrivals journeys. Run through
``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

import threading

import pytest

from browser_journeys import OPT_IN, SKIP_REASON
from link_acquisition import LinkError
from test_major_browser_journeys_find_arrivals import (LIBRARY, PROVISIONAL, VIDEOS, VIEWPORTS,
                                                       WORKS, Sources, _count, _find, _held, _library,
                                                       _read, _smartfind)

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


class Failing(Sources):
    """The library search ends as ``ending`` says, and YouTube refuses the search."""

    def __init__(self, ending: str) -> None:
        super().__init__([f"Sintel Part {n}" for n in range(1, 13)])
        self.ending = ending

    def library(self, text, limit):
        if self.ending != "off":
            yield "results", _library(*range(1, 8), pending=2)
        self._wait("library")
        if self.ending == "off":
            yield "off", {}
        elif self.ending == "incomplete":
            yield "done", {"partial": True, "pending_origins": ["a", "b"], "unavailable_origins": ["a", "b"]}
        # "cut": the stream ends without saying it is done

    def search_youtube(self, value, cancelled):
        self._wait("youtube")
        raise LinkError(409, "YouTube refused the search because too many were made from this address. "
                             "Wait a few minutes, then search again.")


@pytest.mark.parametrize("viewport", VIEWPORTS)
@pytest.mark.parametrize("ending, gate, css, row, status, words", [
    ("incomplete", "library", LIBRARY, 3, "#findStatus", "Incomplete search"),
    ("off", "library", WORKS, 5, "#findStatus", "House search is off"),
    ("cut", "library", LIBRARY, 3, "#findStatus", "Search connection interrupted"),
    ("incomplete", "youtube", WORKS, 5, "#youtubeSearchStatus", "YouTube refused"),
], ids=["library-incomplete", "library-off", "library-cut", "youtube-refused"])
def test_a_longer_status_never_moves_the_row_being_read(viewport, ending, gate, css, row, status, words):
    sources = Failing(ending)
    sources.release("metadata")
    with _find(sources, viewport) as ann:
        page = ann.page
        if viewport[0] > 320:  # a wide page fits these words on one line; make them wrap there too
            page.add_style_tag(content="#findStatus,#youtubeSearchStatus{max-width:200px}")
        _smartfind(page)
        _count(page, PROVISIONAL, 24)
        _count(page, LIBRARY, 0 if ending == "off" else 7)
        _count(page, WORKS, 12)
        place = _read(page, css, row)
        sources.release(gate)
        page.locator(status).filter(has_text=words).wait_for(timeout=8000)
        _held(page, place, f"the {gate} status")
        if gate == "youtube":  # this journey's own refusal
            assert ann.http_errors == ["POST /api/search/youtube -> 409"]
            ann.http_errors.clear()


class Page(list):
    """One page of videos that says another follows."""

    more = True


class TwoPages(Sources):
    def __init__(self) -> None:
        super().__init__(["Sintel Part 1"])
        self.second = threading.Event()

    def search_youtube(self, value, cancelled, offset=0):
        if offset:
            assert self.second.wait(30), "the test never released the second page"
        return Page({"id": f"video{n:06d}", "title": f"Sintel video {n}"} for n in range(offset, offset + 10))


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_loading_more_videos_and_adding_one_never_move_the_video_being_read(viewport):
    sources = TwoPages()
    sources.release_all()
    try:
        with _find(sources, viewport) as ann:
            page = ann.page
            if viewport[0] > 320:
                page.add_style_tag(content="#youtubeSearchStatus{max-width:200px}")
            _smartfind(page)
            for css, count in ((LIBRARY, 7), (VIDEOS, 10), (WORKS, 1), ("#magnetResults .queue-item", 24)):
                _count(page, css, count)
            status = page.locator("#youtubeSearchStatus")

            # Pressed in the page: a real pointer would first scroll the button into view.
            place = _read(page, VIDEOS, 7)
            page.locator("#youtubeMore").evaluate("button => button.click()")
            status.filter(has_text="Loading more").wait_for(timeout=8000)
            _held(page, place, "the loading status")
            sources.second.set()
            _count(page, VIDEOS, 20)

            place = _read(page, VIDEOS, 7)
            page.locator(VIDEOS).nth(7).get_by_role("button").evaluate("button => button.click()")
            status.filter(has_text="Downloads from links are turned off").wait_for(timeout=8000)
            _held(page, place, "the reply to Add")
            assert ann.http_errors == ["POST /api/link-jobs -> 503"]  # this room takes no downloads
            ann.http_errors.clear()
    finally:
        sources.second.set()
