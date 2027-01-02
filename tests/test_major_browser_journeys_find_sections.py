"""Find lists magnet videos, YouTube, music, then books, each with a short first set (#10772).

A real page on a loopback room; the search answers are fixtures, so no provider, peer or
download is contacted. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import json
from contextlib import contextmanager

import pytest

from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Guest, Room, chromium

expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, SKIP_UNLESS_BROWSER_SMOKE]

WIDTHS = [390, 1280]
FILMS = "#magnetResults .queue-item:visible"
ASKED = {kind: "searched" for kind in ("film", "show", "music", "book")}


class Provider:
    kinds = frozenset({"magnet"})
    tools = {"magnet": "fixture"}
    probe = launcher = None

    def search_available(self) -> bool:
        return True

    def magnet_search_available(self) -> bool:
        return True


def _rows(start: int, count: int, kind: str) -> list[dict]:
    return [{"id": f"{n:040x}", "title": f"Sintel {kind} {n}", "kind": kind, "source": "Fixture",
             "seeders": None, "seed_provenance": "unknown"} for n in range(start, start + count)]


def _event(route, results, works=(), coverage=None) -> None:
    final = {"results": results, "works": list(works), "metadata_coverage": ASKED if coverage is None else coverage}
    route.fulfill(content_type="text/event-stream",
                  body=f"event: final\ndata: {json.dumps(final)}\n\nevent: done\ndata: {{}}\n\n")


@contextmanager
def _find(width: int, results=(), works=(), videos: int = 25, library: int = 0):
    room = Room([])
    room.server.link_readiness_provider = Provider()
    copies = [{"origin": "local", "online": True}]
    groups = [{"type": "films", "items": [{"id": f"own-{n}", "title": f"Sintel own copy {n}", "copies": copies}
                                          for n in range(library)]}] if library else []
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": groups, "pending_origins": []}), ("done", {})])
    asked: list[int] = []

    def youtube(route) -> None:
        offset = route.request.post_data_json.get("offset", 0)
        asked.append(offset)
        batch = range(offset, min(offset + 10, videos))
        route.fulfill(json={"results": [{"id": f"video{n:06d}", "title": f"Sintel video {n}"} for n in batch],
                            "more": offset + 10 < videos})

    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (width, 844))
            ann.open("findPanel")
            page = ann.page
            page.route("**/api/search/youtube", youtube)
            page.route("**/api/search/magnets/stream", lambda route: _event(route, list(results), works))
            page.wait_for_function("() => linkCapabilities.magnet_search === true")
            yield page, asked
            ann.assert_clean()
    finally:
        room.close()


def _search(page, words: str = "Sintel") -> None:
    page.locator("#findInput").fill(words)
    page.locator("#findSubmit").click()
    expect(page.locator("#findOnlineStatus")).not_to_contain_text("earching")


def _top(page, selector: str) -> float:
    return page.locator(selector).first.bounding_box()["y"]


MIXED = [*_rows(1, 2, "book"), *_rows(11, 3, "film"), *_rows(21, 2, "music"), *_rows(31, 1, "show")]


@pytest.mark.parametrize("width", WIDTHS)
def test_results_come_as_magnet_videos_then_youtube_then_music_then_books(width):
    works = [{"kind": "music", "title": "Sintel theme", "artist": "Somebody"}, {"kind": "book", "title": "Sintel, the book"}]
    with _find(width, MIXED, works, library=2) as (page, _):
        _search(page)
        places = [_top(page, css) for css in (
            "#findResults .queue-item", "#magnetResults .find-group[data-kind=film] .queue-item",
            "#magnetResults .find-group[data-kind=show] .queue-item", "#youtubeResults .queue-item",
            ".find-group[data-kind=music] .queue-item", ".find-work-group[data-kind=music]",
            ".find-group[data-kind=book] .queue-item", ".find-work-group[data-kind=book]")]
        assert places == sorted(places), places
        # The same order for a keyboard and a screen reader: it is the document's own order.
        assert page.evaluate("""() => [...document.querySelectorAll('#findPanel .queue-item')]
            .filter(el => el.getClientRects().length).map(el => el.dataset.findAnchor.split(':')[0]
              + (el.closest('.find-group') ? '-' + el.closest('.find-group').dataset.kind : ''))
            .filter((name, at, all) => name !== all[at - 1])""") == [
                "library", "magnet-film", "magnet-show", "youtube", "magnet-music", "work", "magnet-book", "work"]
        expect(page.locator("#magnetSearch")).to_have_attribute("data-note", str(len(MIXED)))  # music and books too
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width < 521:
            tall = [row.bounding_box()["height"] for row in page.locator("#magnetResults .queue-item").all()]
            assert max(tall) <= 110, tall
            own = page.locator("#findResults .queue-item").first.bounding_box()
            assert own["height"] <= 90, own


@pytest.mark.parametrize("width", WIDTHS)
def test_show_more_reveals_fetched_rows_says_when_there_are_no_more_and_keeps_the_place(width):
    with _find(width, _rows(1, 34, "film")) as (page, asked):
        _search(page)
        rows, more = page.locator(FILMS), page.get_by_role("button", name="more magnet videos")
        expect(rows).to_have_count(10)
        expect(more).to_have_text("Show 20 more magnet videos")
        more.focus()
        last = rows.last.bounding_box()["y"]
        page.keyboard.press("Enter")
        expect(rows).to_have_count(30)
        expect(more).to_have_text("Show 4 more magnet videos")
        assert rows.nth(9).bounding_box()["y"] == pytest.approx(last, abs=1), "rows already shown moved"
        expect(more).to_be_focused()
        page.keyboard.press("Enter")
        expect(rows).to_have_count(34)
        expect(more).to_have_count(0)
        expect(page.locator("#magnetResultsPanel .find-more p")).to_have_text("End of results.")
        assert page.evaluate("document.activeElement.closest('.queue-item')?.dataset.findAnchor") == f"magnet:{31:040x}"
        assert asked == [0], "revealing fetched rows asks no source again"


@pytest.mark.parametrize("width", WIDTHS)
def test_many_films_never_push_a_series_of_the_same_name_out_of_the_first_rows(width):
    found = [*_rows(1, 14, "film"), *_rows(21, 2, "show"), *_rows(31, 5, "other")]
    with _find(width, found) as (page, _):
        _search(page)
        groups = {kind: page.locator(f"#magnetResults .find-group[data-kind={kind}]")
                  for kind in ("film", "show", "other")}

        def rows() -> dict[str, int]:
            return {kind: group.locator(".queue-item:visible").count() for kind, group in groups.items()}

        for kind, count in (("film", 14), ("show", 2), ("other", 5)):
            expect(groups[kind].locator(".find-group-head")).to_be_visible()
            expect(groups[kind].locator(".find-group-head")).to_contain_text(f"({count})")
        assert rows() == {"film": 5, "show": 2, "other": 3}
        page.get_by_role("button", name="Show 11 more magnet videos").click()
        assert rows() == {"film": 14, "show": 2, "other": 5}
        expect(page.locator("#magnetResultsPanel .find-more p")).to_have_text("End of results.")


def test_youtube_asks_for_its_next_batch_and_gives_the_keyboard_its_place_back():
    with _find(390, _rows(1, 1, "film")) as (page, asked):
        _search(page)
        rows, more = page.locator("#youtubeResults .queue-item"), page.locator("#youtubeMore")
        expect(rows).to_have_count(10)
        more.focus()
        page.keyboard.press("Enter")
        expect(rows).to_have_count(20)
        expect(more).to_be_focused()
        page.keyboard.press("Enter")
        expect(rows).to_have_count(25)
        expect(page.locator("#youtubeEnd")).to_have_text("End of results.")
        assert page.evaluate("document.activeElement.closest('.queue-item')?.dataset.findAnchor") == "youtube:video000020"
        assert asked == [0, 10, 20]


def test_select_all_ticks_only_rows_on_screen_and_says_how_many():
    with _find(1280, _rows(1, 24, "film")) as (page, _):
        _search(page)
        page.get_by_label("Select all Films").check()
        bar = page.locator(".find-bar")
        expect(bar.get_by_role("status")).to_have_text("10 selected: (rows on screen only)")
        assert page.locator(".find-pick:checked").count() == 10
        page.get_by_role("button", name="more magnet videos").click()
        assert page.locator(".find-pick:checked").count() == 10, "new rows are not ticked for the person"
        expect(page.get_by_label("Select all Films")).to_have_js_property("indeterminate", True)


def test_a_repeated_search_keeps_the_rows_that_were_revealed_and_ticked():
    with _find(1280, _rows(1, 24, "film")) as (page, _):
        _search(page)
        page.get_by_role("button", name="more magnet videos").click()
        page.locator(FILMS).nth(20).locator(".find-pick").check()
        page.locator("#magnetSearch").click()
        expect(page.locator("#magnetLiveSummary")).to_have_text("24 magnet results")
        expect(page.locator(FILMS)).to_have_count(24)
        assert page.locator(FILMS).nth(20).locator(".find-pick").is_checked()
        _search(page, "Sintel again")
        expect(page.locator(FILMS)).to_have_count(10)


@pytest.mark.parametrize("width", WIDTHS)
def test_an_empty_source_is_one_short_line(width):
    with _find(width, _rows(1, 1, "film"), videos=0) as (page, _):
        _search(page)
        for css, line in (("#youtubeResultsPanel", "No YouTube videos found."), ("#findMusicPanel", "No music found online."),
                          ("#findBooksPanel", "No books found online.")):
            panel = page.locator(css)
            expect(panel).to_be_visible()
            assert panel.bounding_box()["height"] <= 60, css
            expect(panel.get_by_text(line)).to_be_visible()
        expect(page.locator("#findPanel").get_by_role("heading", name="In your shared libraries")).to_have_count(0)
        assert "recognised works (0)" not in page.locator("#findPanel").inner_text()


def test_a_source_still_being_asked_is_not_called_empty():
    with _find(390, _rows(1, 1, "film")) as (page, _):
        page.route("**/api/search/magnets/stream", lambda route: None)
        page.locator("#findInput").fill("Sintel")
        page.locator("#findSubmit").click()
        expect(page.locator("#findOnlineStatus")).to_contain_text("Still searching magnets")
        expect(page.get_by_text("No music found online.")).to_be_hidden()
        expect(page.get_by_text("No books found online.")).to_be_hidden()


def test_a_search_of_the_libraries_starts_short_too():
    with _find(390, library=14) as (page, _):
        page.locator("#findInput").fill("Sintel")
        rows = page.locator("#findResults .queue-item:visible")
        expect(rows).to_have_count(10)
        page.get_by_role("button", name="more library results").click()
        expect(rows).to_have_count(14)


def test_the_first_result_is_in_view_on_a_phone_and_the_page_is_quiet():
    with _find(390, MIXED) as (page, _):
        _search(page)
        first = page.locator(FILMS).first.bounding_box()
        assert first["y"] + first["height"] <= page.viewport_size["height"], first
        expect(page.locator(".find-kind-chip")).to_be_hidden()
        expect(page.locator("#magnetAvailability")).to_be_hidden()
        note = page.locator("#findDownloadNote")
        expect(note).to_contain_text("can be found but not downloaded here yet.")
        why = page.locator("#findDownloadWhy")
        expect(why).to_have_text("Why?")
        assert why.bounding_box()["height"] >= 44
        why.click()
        expect(page.locator("#magnetAvailability")).to_be_visible()
        expect(page.locator("#magnetAvailability")).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.locator("#magnetAvailability")).to_be_hidden()
        small = page.evaluate("""() => [...document.querySelectorAll('#findPanel button')]
            .filter(b => b.getClientRects().length && b.getBoundingClientRect().height < 44).map(b => b.id || b.textContent)""")
        assert small == []


def test_a_recognised_title_settles_its_place_before_its_rows_appear():
    """The final answer may bring a better match, but rows on screen do not change places for it."""
    with _find(1280) as (page, _):
        page.evaluate("""() => {
          const real = window.fetch;
          window.fetch = (url, options) => url !== "/api/search/magnets/stream" ? real(url, options)
            : Promise.resolve(new Response(new ReadableStream({start(c) { window.findStream = c }})));
        }""")
        send = """([event, payload]) => window.findStream.enqueue(new TextEncoder().encode(
            `event: ${event}\\ndata: ${JSON.stringify(payload)}\\n\\n`))"""
        page.locator("#findInput").fill("alien")
        page.locator("#findSubmit").click()
        page.mouse.move(1, 1)
        page.wait_for_function("() => window.findStream")
        other = {"kind": "film", "title": "Alien Nation", "match_rank": 1}
        page.evaluate(send, ["works", {"works": [other]}])
        titles = page.locator(".find-work-catalogue")
        expect(titles).to_be_visible()
        after = "el => Boolean(document.getElementById('youtubeResultsPanel').compareDocumentPosition(el) & 4)"
        assert titles.evaluate(after)
        page.evaluate(send, ["final", {"results": _rows(1, 1, "film"), "works": [
            {"kind": "film", "title": "Alien", "match_rank": 2}, other]}])
        page.evaluate(send, ["done", {}])
        expect(titles).to_contain_text("Alien Nation")
        expect(page.locator(FILMS)).to_have_count(1)
        assert titles.evaluate(after), "the titles moved after they were on screen"


def test_a_phone_shows_two_lines_of_pills_and_the_other_filters_one_press_away():
    with _find(390, MIXED) as (page, _):
        pills = "#findPanel .find-pills button"
        lines = """css => new Set([...document.querySelectorAll(css)].filter(b => b.getClientRects().length)
            .map(b => Math.round(b.getBoundingClientRect().top))).size"""
        _search(page)
        assert page.evaluate(lines, pills) <= 2
        books, more = page.locator("#findChips [data-kind=book]"), page.locator("#findMoreKinds")
        expect(books).to_be_hidden()
        expect(more).to_have_attribute("aria-expanded", "false")
        more.focus()
        page.keyboard.press("Enter")
        expect(more).to_be_focused()
        expect(more).to_have_attribute("aria-expanded", "true")
        books.focus()
        page.keyboard.press("Enter")
        expect(books).to_have_attribute("aria-pressed", "true")
        more.click()
        expect(books).to_be_visible()  # a filter that is on is never out of sight
        books.focus()
        page.keyboard.press("Enter")
        expect(books).to_have_attribute("aria-pressed", "false")
        expect(books).to_be_focused()


def test_the_count_is_said_once_besides_the_pill():
    with _find(390, _rows(1, 3, "film")) as (page, _):
        _search(page)
        expect(page.locator("#findOnlineStatus")).to_have_text("Found 3 magnet results and 10 YouTube results.")
        expect(page.locator("#magnetSearch")).to_have_attribute("data-note", "3")
        for line in ("#magnetLiveSummary", "#youtubeSearchStatus"):
            box = page.locator(line).bounding_box()
            assert box["width"] <= 1 and box["height"] <= 1, line  # still there for a screen reader


def test_what_the_words_were_taken_for_sits_behind_the_information_button():
    with _find(390) as (page, _):
        final = {"results": _rows(1, 1, "film"), "works": [], "metadata_coverage": ASKED,
                 "classification": {"kind": "unknown", "reason": "No clear match"}}
        page.route("**/api/search/magnets/stream", lambda route: route.fulfill(
            content_type="text/event-stream",
            body=f"event: final\ndata: {json.dumps(final)}\n\nevent: done\ndata: {{}}\n\n"))
        _search(page)
        chip = page.locator(".find-kind-chip")
        expect(chip).to_have_text("Not sure")
        expect(chip).to_be_hidden()
        page.locator("#findInfo").click()
        expect(chip).to_be_visible()
        explained = page.locator(".find-kind").evaluate("el => getComputedStyle(el, '::before').content")
        assert explained == '"Searched as"'
