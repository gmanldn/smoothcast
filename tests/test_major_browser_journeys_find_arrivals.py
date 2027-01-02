"""#9452: Find stays still while each kind of result arrives on its own, in a real headless browser.

SmartFind asks the shared library, YouTube, the work catalogue and the magnet sources at
once. The production routes answer; only the four providers behind them are replaced, and
each one is held until the test releases it, so one source lands at a time. Nothing leaves
the host. Run through ``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

from contextlib import contextmanager
import threading

import pytest

from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              SKIP_UNLESS_BROWSER_SMOKE]

QUERY = "Sintel"
VIEWPORTS = [(320, 640), (1280, 900)]
LIBRARY = "#findResults .queue-item"
VIDEOS = "#youtubeResults .queue-item"
WORKS = ".find-work-catalogue .queue-item"
PROVISIONAL = ".find-progress-results .queue-item"
FINAL = "#magnetResults .queue-item"


def _magnet(n: int) -> dict:
    return {"id": f"{n:040x}", "title": QUERY, "kind": "film", "source": "Fixture catalogue",
            "seeders": None, "seeders_observed_at": None, "seed_provenance": "unknown"}


def _library(*numbers: int, pending: int) -> dict:
    copies = [{"origin": "local", "online": True}]
    return {"groups": [{"type": "films", "items": [
        {"id": f"film-{n}", "title": f"{QUERY} library copy {n}", "copies": copies} for n in numbers]}],
        "pending_origins": ["study"] * pending}


class Sources:
    """Every source SmartFind asks, each silent until its own gate opens."""

    # The readiness fields the room status publishes (``portal`` reads them as flags only).
    kinds = frozenset({"magnet"})
    tools = {"magnet": "fixture"}
    probe = launcher = None

    def __init__(self, works: list[str]) -> None:
        self.works = [{"kind": "film", "title": title, "year": 2010} for title in works]
        self.magnets = [_magnet(n) for n in range(1, 25)]
        self.gates = {name: threading.Event() for name in
                      ("library", "library_more", "youtube", "metadata", "final")}
        self.asked: list[str] = []

    def release(self, name: str) -> None:
        self.gates[name].set()

    def release_all(self) -> None:
        for gate in self.gates.values():
            gate.set()

    def _wait(self, name: str) -> None:
        assert self.gates[name].wait(30), f"the test never released {name}"

    def search_available(self) -> bool:
        return True

    def magnet_search_available(self) -> bool:
        return True

    def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
        self.asked.append("magnets")
        rows = [dict(row) for row in self.magnets]
        on_source("archive", rows)
        self._wait("final")
        return rows

    def search_youtube(self, value, cancelled) -> list[dict]:
        self.asked.append("youtube")
        self._wait("youtube")
        return [{"id": f"video{n:06d}", "title": f"{QUERY} video {n}"} for n in range(10)]

    def library(self, text, limit):
        self.asked.append("library")
        self._wait("library")
        yield "results", _library(5, 6, 7, pending=1)
        self._wait("library_more")  # a second computer answers, and its films sort first
        yield "more", _library(*range(1, 8), pending=0)
        yield "done", {}

    def lookup(self, name) -> list[dict]:
        self.asked.append("metadata")
        self._wait("metadata")
        return [dict(row) for row in self.works]


@contextmanager
def _find(sources: Sources, viewport: tuple[int, int], queue: tuple[str, ...] = ()):
    room = Room(list(queue))
    room.server.link_readiness_provider = sources
    room.server.library_search_stream = sources.library
    room.server.find_lookup = sources.lookup
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            ann.open("findPanel")
            # Judge the page's own anchor, not Chromium's automatic scroll anchoring.
            ann.page.add_style_tag(content="html{overflow-anchor:none}")
            yield ann
            ann.assert_clean()
            assert room.app.queue == list(queue), "searching must not edit Up Next"
    finally:
        sources.release_all()
        room.close()


def _smartfind(page, *, again: bool = False) -> None:
    if not again:  # typing, even the same words, starts a new result set
        page.locator("#findInput").fill(QUERY)
    page.locator("#findSubmit").click()
    page.mouse.move(1, 1)  # a pointer resting on results holds the catalogue where it is


def _count(page, selector: str, wanted: int) -> None:
    page.wait_for_function("([css, n]) => document.querySelectorAll(css).length === n",
                           arg=[selector, wanted], timeout=8000)


def _counts(page) -> list[int]:
    """Rows from the library, YouTube, the work catalogue and the magnet sources."""
    return [page.locator(css).count() for css in (LIBRARY, VIDEOS, WORKS, f"{PROVISIONAL}, {FINAL}")]


def _read(page, selector: str, nth: int) -> dict:
    """Scroll as a reader would, so row ``nth`` sits under the app bar; return where it is."""
    place = page.evaluate("""([css, nth]) => {
        const top = document.getElementById('appBar').getBoundingClientRect().bottom;
        const row = document.querySelectorAll(css)[nth];
        window.scrollTo(0, window.scrollY + row.getBoundingClientRect().top - top - 4);
        const y = row.getBoundingClientRect().top;
        return {key: row.dataset.findAnchor, y, page: y + window.scrollY,
                seen: y >= top - 1 && y < innerHeight};
    }""", [selector, nth])
    assert place["key"] and place["seen"] and page.evaluate("window.scrollY") > 1, place
    return place


def _held(page, place: dict, arrival: str) -> None:
    """The row did not move on screen, although ``arrival`` really moved it on the page."""
    now = page.evaluate("""key => new Promise(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(() => {
            const row = [...document.querySelectorAll('#findPanel [data-find-anchor]')]
                .find(el => el.dataset.findAnchor === key && el.getClientRects().length);
            const y = row ? row.getBoundingClientRect().top : null;
            resolve({y, page: row ? y + window.scrollY : null});
        })))""", place["key"])
    assert now["y"] is not None, f"{place['key']} vanished when {arrival} arrived"
    assert abs(now["page"] - place["page"]) > 10, f"{arrival} must land above the reader to prove anything"
    assert now["y"] == pytest.approx(place["y"], abs=1), f"{arrival} moved the row being read"


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_library_then_youtube_then_metadata_never_move_the_row_being_read(viewport):
    """The typed film's own title goes above the videos, so metadata lands above a video reader."""
    sources = Sources([QUERY, "Sintel Returns", "Sintel Revisited"])
    with _find(sources, viewport) as ann:
        page = ann.page
        _smartfind(page)
        _count(page, PROVISIONAL, 24)
        assert _counts(page) == [0, 0, 0, 24], "the other three sources are still out"

        place = _read(page, PROVISIONAL, 9)
        sources.release("library")
        _count(page, LIBRARY, 3)
        assert _counts(page) == [3, 0, 0, 24]
        _held(page, place, "the library")

        # The reader moves up to a library film; another computer's films sort above it.
        place = _read(page, LIBRARY, 1)
        assert place["key"] == "library:films:film-6"
        sources.release("library_more")
        _count(page, LIBRARY, 7)
        _held(page, place, "a second library")

        sources.release("youtube")
        _count(page, VIDEOS, 10)
        assert _counts(page) == [7, 10, 0, 24]
        place = _read(page, VIDEOS, 3)
        sources.release("metadata")
        _count(page, WORKS, 3)
        assert _counts(page) == [7, 10, 3, 24]
        _held(page, place, "metadata")

        place = _read(page, VIDEOS, 3)
        sources.release("final")
        _count(page, FINAL, 24)
        assert page.locator(".find-progress-results").is_hidden()
        _held(page, place, "the final answer")
        # Typing suggestions may also ask the library and the catalogue; these two are search only.
        assert [sources.asked.count(name) for name in ("magnets", "youtube")] == [1, 1]


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_metadata_then_youtube_then_library_keep_the_open_card_in_place(viewport):
    """Works that only contain the typed words rest below the videos, so videos land above them."""
    sources = Sources([f"Sintel Part {n}" for n in range(1, 13)])
    with _find(sources, viewport) as ann:
        page = ann.page
        _smartfind(page)
        _count(page, PROVISIONAL, 24)
        sources.release("metadata")
        _count(page, WORKS, 12)
        assert _counts(page) == [0, 0, 12, 24], "metadata does not wait for the other sources"

        card = page.locator(WORKS).nth(5).locator("details")
        card.locator("summary").focus()
        page.keyboard.press("Enter")
        assert card.evaluate("el => el.open") is True
        order = page.locator(f"{WORKS} strong").all_inner_texts()
        page.evaluate("css => document.querySelectorAll(css)[5].probe = 'same node'", WORKS)

        def undisturbed(arrival: str) -> None:
            _held(page, place, arrival)
            assert page.evaluate("""css => {
                const row = document.querySelectorAll(css)[5], card = row.querySelector('details');
                return [row.probe, card.open, card.contains(document.activeElement)];
            }""", WORKS) == ["same node", True, True], f"{arrival} redrew identical metadata"
            assert page.locator(f"{WORKS} strong").all_inner_texts() == order

        place = _read(page, WORKS, 5)
        sources.release("youtube")
        _count(page, VIDEOS, 10)
        assert _counts(page) == [0, 10, 12, 24]
        undisturbed("YouTube")

        place = _read(page, WORKS, 5)
        sources.release("library")
        _count(page, LIBRARY, 3)
        assert _counts(page) == [3, 10, 12, 24]
        undisturbed("the library")

        place = _read(page, WORKS, 5)
        sources.release("library_more")
        sources.release("final")
        _count(page, FINAL, 24)
        _count(page, LIBRARY, 7)
        undisturbed("the final answer")


def _painted(page) -> None:
    """Two frames: a scroll made before this has fired its event, which comes ahead of the frame."""
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def _watch_scroll(page) -> None:
    _painted(page)  # the setup's own scroll is over
    page.evaluate("""() => {
        window.scrolledTo = [];
        window.addEventListener('scroll', () => window.scrolledTo.push(window.scrollY));
    }""")


def _deliver_everything(page, sources: Sources, still) -> None:
    for gate, css, wanted in (("library", LIBRARY, 3), ("library_more", LIBRARY, 7),
                              ("youtube", VIDEOS, 10), ("metadata", WORKS, 3), ("final", FINAL, 24)):
        sources.release(gate)
        _count(page, css, wanted)
        _painted(page)
        still(gate)


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_results_never_scroll_a_reader_at_the_top_of_find(viewport):
    sources = Sources([QUERY, "Sintel Returns", "Sintel Revisited"])
    with _find(sources, viewport) as ann:
        page = ann.page
        _smartfind(page)
        _count(page, PROVISIONAL, 24)
        page.evaluate("window.scrollTo(0, 0)")
        assert page.evaluate("document.documentElement.scrollHeight > innerHeight"), "the page can scroll"
        _watch_scroll(page)

        def still(arrival: str) -> None:
            assert page.evaluate("[window.scrollY, window.scrolledTo]") == [0, []], \
                f"{arrival} scrolled a page that was at the top"

        _deliver_everything(page, sources, still)


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_results_never_scroll_another_pane(viewport):
    sources = Sources([QUERY, "Sintel Returns", "Sintel Revisited"])
    with _find(sources, viewport, tuple(f"/media/Film {n:02d}.mkv" for n in range(40))) as ann:
        page = ann.page
        _smartfind(page)
        _count(page, PROVISIONAL, 24)
        ann.open("queuePanel")
        page.wait_for_function("() => document.querySelectorAll('#queuePanel [data-queue-id]').length >= 20")
        page.evaluate("window.scrollTo(0, 500)")
        _watch_scroll(page)
        place = page.evaluate("window.scrollY")
        assert place > 100, "Up Next must be scrolled for this to prove anything"

        def still(arrival: str) -> None:
            assert page.evaluate("[window.scrollY, window.scrolledTo, location.hash]") \
                == [place, [], "#queuePanel"], f"{arrival} scrolled Up Next"

        _deliver_everything(page, sources, still)


def _show_every_magnet(page) -> None:
    """Magnet videos start with a short first set (#10772)."""
    more = page.get_by_role("button", name="more magnet videos")
    while more.count():
        more.click()
    page.mouse.move(1, 1)


def _shown_once(page, magnets: int) -> None:
    keys = page.evaluate("""() => [...document.querySelectorAll('#findPanel [data-find-anchor]')]
        .filter(el => el.getClientRects().length).map(el => el.dataset.findAnchor)""")
    assert sorted(keys) == sorted(set(keys)), "a result is listed twice"
    assert sum(key.startswith("magnet:") for key in keys) == magnets


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_repeating_a_search_never_lists_a_result_twice(viewport):
    sources = Sources([QUERY, "Sintel Returns", "Sintel Revisited"])
    for gate in ("library", "library_more", "youtube", "metadata"):
        sources.release(gate)
    with _find(sources, viewport) as ann:
        page = ann.page
        _smartfind(page)
        _count(page, PROVISIONAL, 24)
        # Again before the first search has finished: its rows are replaced, not added to.
        _smartfind(page, again=True)
        page.wait_for_function("() => document.getElementById('magnetLiveSummary').textContent.startsWith('24 results')")
        _count(page, PROVISIONAL, 24)
        _show_every_magnet(page)
        _shown_once(page, 24)
        sources.release("final")
        _count(page, FINAL, 24)
        _count(page, VIDEOS, 10)
        _count(page, WORKS, 3)
        _count(page, LIBRARY, 7)
        _show_every_magnet(page)
        _shown_once(page, 24)

        # Again once it has finished: the sources repeat every row and add one.
        sources.gates["final"].clear()
        sources.magnets.append(_magnet(25))
        _smartfind(page, again=True)
        page.locator(PROVISIONAL).first.wait_for(timeout=8000)
        assert sources.asked.count("magnets") == 3
        assert page.locator(PROVISIONAL).evaluate_all("rows => rows.map(r => r.dataset.findAnchor)") \
            == [f"magnet:{25:040x}"], "only the new row is provisional; the others are already listed"
        _shown_once(page, 25)
        sources.release("final")
        _count(page, FINAL, 25)
        _count(page, VIDEOS, 10)
        _count(page, LIBRARY, 7)
        _shown_once(page, 25)
        assert _counts(page)[:3] == [7, 10, 3]


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_a_library_search_that_starts_late_never_moves_the_row_being_read(viewport):
    """#10477: magnet results can be on screen before the typing delay starts the library search."""
    sources = Sources([QUERY])
    with _find(sources, viewport) as ann:
        page = ann.page
        page.evaluate("""() => {
            const real = window.setTimeout;
            window.heldStarts = [];
            window.setTimeout = (run, ms, ...rest) =>
                ms === 120 ? (window.heldStarts.push(run), 0) : real(run, ms, ...rest);
        }""")
        page.locator("#findInput").fill(QUERY)
        page.locator("#magnetSearch").click()
        page.mouse.move(1, 1)
        _count(page, PROVISIONAL, 24)
        assert page.locator("#findStatus").inner_text() == "", "the library search has not started"
        place = _read(page, PROVISIONAL, 9)
        assert page.evaluate("window.heldStarts.splice(0).map(run => run()).length") >= 1
        page.locator("#findStatus").filter(has_text="Searching shared libraries").wait_for(timeout=8000)
        _held(page, place, "the late library search")
