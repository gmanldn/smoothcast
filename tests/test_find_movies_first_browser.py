"""#8957 Find: the typed film leads the results; Music and Books start closed.

Headless browser over the production room page; only the search answers are synthetic.
"""
from __future__ import annotations

import json

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


class Provider:
    kinds = frozenset({"magnet", "youtube"})
    tools = {"magnet": "fixture", "youtube": "fixture"}
    probe = launcher = None

    def search_available(self) -> bool:
        return True

    def magnet_search_available(self) -> bool:
        return True


def _works(*films: dict) -> list[dict]:
    return [*({"kind": "film", **film} for film in films),
            *({"kind": "music", "title": f"Song {n}"} for n in range(20)),
            *({"kind": "book", "title": f"Book {n}"} for n in range(20))]


def _answer(route, works: list[dict]) -> None:
    # One download row: with none, a lone catalogue match is searched again by title (#8820).
    row = {"id": "a" * 40, "title": "Open download", "kind": "film"}
    final = {"results": [row], "works": works,
             "metadata_coverage": {k: "searched" for k in ("film", "show", "music", "book")}}
    route.fulfill(content_type="text/event-stream",
                  body=f"event: final\ndata: {json.dumps(final)}\n\nevent: done\ndata: {{}}\n\n")


def _videos(route) -> None:
    route.fulfill(json={"results": [{"id": f"video{n:06d}", "title": f"Video {n}"} for n in range(10)]})


@pytest.fixture
def find():
    room = Room([])
    room.server.link_readiness_provider = Provider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 800))
            ann.open("findPanel")
            ann.page.route("**/api/search/youtube", _videos)
            yield ann
            ann.assert_clean()
    finally:
        room.close()


def _search(page, query: str, works: list[dict]) -> None:
    page.route("**/api/search/magnets/stream", lambda route: _answer(route, works))
    page.locator("#findInput").fill(query)
    page.locator("#magnetSearch").click()
    page.locator(".find-work-group").first.wait_for()


def _leads(page) -> bool:
    return page.evaluate("document.querySelector('#youtubeResultsPanel').previousElementSibling"
                         ".classList.contains('find-work-catalogue')")


def _open(page, kind: str) -> bool:
    return page.locator(f".find-work-group[data-kind={kind}]").evaluate("el => el.open")


@pytest.mark.parametrize("query,film", [
    ("alien", {"title": "Alien", "match_rank": 2}),
    ("godfather", {"title": "The Godfather", "match_rank": 1}),
    ("godfahter", {"title": "The Godfather", "match_rank": 0}),
])
def test_the_typed_film_leads_and_long_lists_start_closed(find, query, film):
    page = find.page
    _search(page, query, _works(film))
    assert _leads(page)
    assert _open(page, "film") and not _open(page, "music") and not _open(page, "book")
    head = page.locator(".find-work-group[data-kind=music]>summary")
    assert "(20)" in head.inner_text()
    head.click()
    assert _open(page, "music")
    # The same query again, with one more work: a re-render of the same groups.
    late = [*_works(film), {"kind": "show", "title": "Late arrival"}]
    page.route("**/api/search/magnets/stream", lambda route: _answer(route, late))
    page.locator("#magnetSearch").click()
    page.locator(".find-work-group[data-kind=show] li.queue-item").wait_for(state="attached")
    assert _open(page, "music") and not _open(page, "book")


@pytest.mark.parametrize("query,film", [
    ("sigourney weaver", {"title": "Alien", "match_rank": 0, "matched_person": "Sigourney Weaver"}),
    ("alien", {"title": "Alien Nation", "match_rank": 1}),
    ("ridley scott", {"title": "Alien", "match_rank": 0}),
])
def test_other_film_matches_stay_below_the_videos(find, query, film):
    _search(find.page, query, _works(film))
    assert not _leads(find.page)


def test_a_new_query_returns_the_catalogue_to_its_place(find):
    page = find.page
    _search(page, "alien", _works({"title": "Alien", "match_rank": 2}))
    page.locator("#findInput").fill("aliens at home")
    assert not _leads(page)
    assert page.locator(".find-work-catalogue").is_hidden()


def test_painted_videos_do_not_move_under_the_pointer(find):
    page, waiting = find.page, []
    page.route("**/api/search/magnets/stream", lambda route: waiting.append(route))
    page.locator("#findInput").fill("alien")
    page.locator("#youtubeSearch").click()
    page.locator("#magnetSearch").click()
    first = page.locator("#youtubeResults li").first
    first.wait_for()
    first.hover()
    before = first.bounding_box()["y"]
    for _ in range(100):
        if waiting:
            break
        page.wait_for_timeout(50)
    _answer(waiting[0], _works({"title": "Alien", "match_rank": 2}))
    page.locator(".find-work-group").first.wait_for()
    assert not _leads(page)
    assert first.bounding_box()["y"] == before
