"""#8957 Find: the typed film leads the results; Music and Books start closed.

Headless browser over the production room page; only the search answers are synthetic.
"""
from __future__ import annotations

import json

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

expect = pytest.importorskip("playwright.sync_api").expect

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


def _answer(route, works: list[dict], downloads: bool = True, books: str = "searched") -> None:
    # One download row: with none, a lone catalogue match is searched again by title (#8820).
    row = {"id": "a" * 40, "title": "Open download", "kind": "film"}
    final = {"results": [row] if downloads else [], "works": works,
             "metadata_coverage": {**dict.fromkeys(("film", "show", "music"), "searched"), "book": books}}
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
    page.locator(".find-work-group:visible").first.wait_for()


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


def test_the_film_sits_above_videos_that_are_not_in_use(find):
    page = find.page
    page.locator("#findInput").fill("alien")
    page.locator("#youtubeSearch").click()
    video = page.locator("#youtubeResults li").first
    video.wait_for()
    page.mouse.move(0, 0)
    page.route("**/api/search/magnets/stream",
               lambda route: _answer(route, _works({"title": "Alien", "match_rank": 2})))
    page.locator("#magnetSearch").evaluate("el => el.click()")
    film = page.locator(".find-work-group[data-kind=film] li.queue-item")
    film.wait_for()
    assert film.bounding_box()["y"] < video.bounding_box()["y"]


def test_a_typo_with_no_downloads_still_leads_after_the_title_is_searched(find):
    page = find.page

    def answer(route):
        typed = route.request.post_data_json["q"]
        rank = 2 if typed == "The Godfather" else 0
        _answer(route, _works({"title": "The Godfather", "match_rank": rank}), downloads=False)

    page.route("**/api/search/magnets/stream", answer)
    page.locator("#findInput").fill("godfahter")
    page.locator("#magnetSearch").click()
    # expect() polls from outside the page; a string predicate needs eval, which the CSP blocks.
    expect(page.locator("#findInput")).to_have_value("The Godfather")
    page.locator(".find-work-group:visible").first.wait_for()
    assert _leads(page)


def _frames(page) -> None:
    """Let the page finish the frame: the row hold corrects the scroll position as each frame is laid out."""
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def test_painted_videos_do_not_move_under_the_pointer(find):
    page = find.page
    page.locator("#findInput").fill("alien")
    page.locator("#youtubeSearch").click()
    first = page.locator("#youtubeResults li").first
    first.wait_for()
    first.hover()
    _frames(page)
    before = first.bounding_box()["y"]
    page.route("**/api/search/magnets/stream",
               lambda route: _answer(route, _works({"title": "Alien", "match_rank": 2})))
    page.locator("#magnetSearch").evaluate("el => el.click()")  # the pointer stays on the video
    page.locator(".find-work-group:visible").first.wait_for()
    assert not _leads(page)
    # Magnet results now grow above the videos (#10131): the page scrolls by the same amount,
    # to the nearest whole pixel, and the pointer stays on the same row.
    _frames(page)
    assert abs(first.bounding_box()["y"] - before) <= 0.5


_HELD_STREAM = """() => {
  const real = window.fetch;
  window.fetch = (url, options) => url !== "/api/search/magnets/stream" ? real(url, options)
    : Promise.resolve(new Response(new ReadableStream({start(c) { window.findStream = c }})));
}"""
_SEND = """([event, payload]) => {
  const block = `event: ${event}\\ndata: ${JSON.stringify(payload)}\\n\\n`;
  window.findStream.enqueue(new TextEncoder().encode(block));
  if (event === "done") window.findStream.close();
}"""


def test_a_card_opened_while_results_arrive_stays_open_until_a_new_query(find):
    """#9237: progress draws the cards; the final answer must redraw, not replace, them."""
    page = find.page
    page.route("**/api/find/watch", lambda route: route.fulfill(json={"providers": []}))
    page.evaluate(_HELD_STREAM)
    works = [{"kind": "film", "title": "Elf", "year": 2003, "match_rank": 2}]
    card = page.locator(".find-work-details")

    def progress(query: str) -> None:
        page.evaluate("window.findStream = null")
        page.locator("#findInput").fill(query)
        page.locator("#magnetSearch").click()
        page.wait_for_function("() => window.findStream !== null")
        page.evaluate(_SEND, ["works", {"works": works}])
        card.wait_for()

    def final(row: str) -> None:
        results = [{"id": "a" * 40, "title": row, "kind": "film"}]
        page.evaluate(_SEND, ["final", {"results": results, "works": works}])
        page.evaluate(_SEND, ["done", {}])
        page.get_by_text(row).wait_for()

    progress("elf")
    card.locator("summary").click()
    final("First download")
    assert card.evaluate("el => el.open")
    progress("elf the musical")
    assert not card.evaluate("el => el.open")
    final("Second download")
    assert not card.evaluate("el => el.open")


def test_smartfind_keeps_book_and_tv_works_without_magnet_results(find):
    """#10604: one query can name two works, even with no download worker."""
    page = find.page
    query = "strike running grave"
    works = [
        {"kind": "show", "title": "Strike", "match_rank": 1},
        {"kind": "book", "title": "The Running Grave", "author": "Robert Galbraith",
         "year": 2023, "match_rank": 1},
    ]
    submitted = []

    def answer(route):
        submitted.append(route.request.post_data_json["q"])
        _answer(route, works, downloads=False)

    page.route("**/api/search/magnets/stream", answer)
    page.locator("#findInput").fill(query)
    page.locator("#findSubmit").click()

    catalogue = page.locator(".find-work-catalogue")
    expect(catalogue).to_be_visible()
    expect(page.locator("#magnetLiveSummary")).to_have_text("No magnets found")
    expect(page.locator("#magnetResults .queue-item")).to_have_count(0)

    for kind, title in (("show", "Strike"), ("book", "The Running Grave")):
        group = page.locator(f".find-work-group[data-kind={kind}]")
        expect(group.locator("li.queue-item")).to_have_count(1)
        assert _open(page, kind), "compact TV and book results must both be expanded"
        row = group.locator("li.queue-item")
        expect(row).to_be_visible()
        expect(row).to_contain_text(title)

    expect(page.locator(".find-work-group[data-kind=book] li.queue-item")).to_contain_text(
        "Robert Galbraith")
    expect(page.locator("#youtubeResults li").first).to_be_visible()
    expect(page.locator("#findInput")).to_have_value(query)
    assert submitted == [query], "multiple work identities must not trigger a replacement query"
    assert _leads(page), "compact recognised works should lead unrelated YouTube results"
    assert catalogue.evaluate(
        "el => !document.getElementById('magnetResultsPanel').contains(el)")


LINKED = [
    {"kind": "show", "title": "Strike", "year": 2017, "match_rank": 1, "identity_id": "tvmaze:show:22390",
     "catalogue_url": "https://www.tvmaze.com/shows/22390/strike"},
    {"kind": "show", "title": "Strike Back", "year": 2010, "match_rank": 1, "identity_id": "tvmaze:show:1"},
    {"kind": "book", "title": "The Running Grave", "author": "Robert Galbraith", "year": 2023, "match_rank": 1,
     "identity_id": "apple:ebook:1", "catalogue_url": "https://books.apple.com/gb/book/the-running-grave/id1",
     "adapted_as": ["tvmaze:show:22390", "tvmaze:show:404"],
     "audiobook": {"title": "The Running Grave", "year": 2023, "identity_id": "apple:audiobook:2",
                   "catalogue_url": "https://books.apple.com/gb/audiobook/the-running-grave/id2"}},
    {"kind": "book", "format": "audiobook", "title": "Strike Out", "author": "Somebody Else", "match_rank": 1,
     "identity_id": "apple:audiobook:3"},
]


def _groups(page) -> list[str]:
    return page.eval_on_selector_all(".find-work-group", "els => els.filter(e => e.checkVisibility()).map(e => e.dataset.kind)")


@pytest.mark.parametrize("width", [390, 1280])
def test_books_and_audiobooks_filter_and_say_what_they_hold(find, width):
    """#10604: each filter shows its own titles, with a source link and no way to play them."""
    page = find.page
    page.set_viewport_size({"width": width, "height": 800})
    _search(page, "strike running grave", LINKED)
    assert _groups(page) == ["show", "book", "audiobook"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    books, audiobooks = (page.locator(f"#findChips button[data-kind={kind}]") for kind in ("book", "audiobook"))
    if width < 521:
        page.get_by_role("button", name="More filters").click()
    books.click()
    expect(books).to_have_attribute("aria-pressed", "true")
    assert _groups(page) == ["book"]
    expect(page.locator("#findStatus")).to_have_text(
        "Shared libraries do not list books. Any titles SmartFind found online are listed below.")
    audiobooks.click()
    expect(books).to_have_attribute("aria-pressed", "false")
    assert _groups(page) == ["audiobook"]
    rows = page.locator(".find-work-group[data-kind=audiobook] li.queue-item")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("Audiobook edition of the book “The Running Grave”")
    expect(rows.last).not_to_contain_text("edition of")
    rows.first.locator("summary").click()
    link = rows.first.get_by_role("link")
    expect(link).to_have_attribute("href", "https://books.apple.com/gb/audiobook/the-running-grave/id2")
    expect(rows.first).to_contain_text("file availability not established")
    expect(page.locator(".find-work-catalogue button")).to_have_count(0)
    audiobooks.click()
    assert _groups(page) == ["show", "book", "audiobook"]


@pytest.mark.parametrize("state, text", [
    ("searched", "No audiobooks found online for this search."),
    ("partial", "No audiobooks found online so far. The lookup is not complete."),
])
def test_the_audiobook_filter_says_when_there_are_none(find, state, text):
    page = find.page
    page.route("**/api/search/magnets/stream", lambda route: _answer(route, LINKED[:2], books=state))
    page.locator("#findInput").fill("strike")
    page.locator("#magnetSearch").click()
    page.locator(".find-work-group:visible").first.wait_for()
    page.locator("#findChips button[data-kind=audiobook]").click()
    none = page.get_by_text(text)
    expect(none).to_be_visible()
    page.locator("#findChips button[data-kind=show]").click()
    expect(none).to_have_count(0)
    assert _groups(page) == ["show"]
    page.locator("#findInput").fill("")
    page.locator("#findChips button[data-kind=book]").click()
    expect(page.locator("#findStatus")).to_have_text(
        "Shared libraries do not list books. Type a title or an author, then select SmartFind to look it up online.")


def test_a_book_and_its_tv_series_name_each_other_only_when_linked(find):
    page = find.page
    _search(page, "strike running grave", LINKED)
    shows = page.locator(".find-work-group[data-kind=show] li.queue-item")
    expect(shows.first.locator(".find-work-link")).to_have_text("TV series of the book “The Running Grave”")
    expect(shows.last.locator(".find-work-link")).to_have_count(0)
    link = page.locator(".find-work-group[data-kind=book] .find-work-link")
    expect(link).to_have_text("Book of the TV series “Strike” · Also an audiobook")
    expect(link).to_be_visible()


def test_a_show_searched_by_name_says_only_its_first_episode_was_asked_for(find):
    page = find.page
    row = {"id": "a" * 40, "title": "Strike.S01E01.720p", "kind": "show", "addon": True}

    def answer(route):
        named = "S0" in route.request.post_data_json["q"]
        final = {"results": [row], "works": LINKED[:1], **({} if named else {"episode_assumed": True})}
        route.fulfill(content_type="text/event-stream",
                      body=f"event: final\ndata: {json.dumps(final)}\n\nevent: done\ndata: {{}}\n\n")

    page.route("**/api/search/magnets/stream", answer)
    page.locator("#findInput").fill("strike")
    page.locator("#findSubmit").click()
    note = page.locator("#magnetEpisodeNote")
    expect(note).to_be_visible()
    expect(note).to_contain_text("You named no episode, so your addons were asked for season 1, episode 1 only.")
    page.locator("#findInput").fill("strike S02E01")
    expect(note).to_be_hidden()
    page.locator("#findSubmit").click()
    expect(page.locator("#magnetResults .queue-item")).to_have_count(1)
    expect(note).to_be_hidden()
