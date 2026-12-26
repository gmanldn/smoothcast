"""#2070 Find torrent groups in a real headless browser: keyboard, mobile, all four kinds.

Drives the production room page through the real ``/api/search/magnets`` route.
Only the external provider is replaced, by a deterministic synthetic Sherlock
fixture, so no catalogue, peer, tracker or download is ever contacted. Run through
``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import re
import time

import pytest

import find_extras
import magnet_sources
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until
from store import Store

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

OBSERVED = time.time()


def _row(n: int, title: str, kind: str, seeders: int | None) -> dict:
    return {"id": f"{n:040x}", "title": title, "kind": kind, "source": "Fixture catalogue",
            "seeders": seeders, "seeders_observed_at": OBSERVED if seeders is not None else None,
            "seed_provenance": "observed" if seeders is not None else "unknown"}


# Provider order is deliberately not the display order: the page must group and seed-rank.
FIXTURE = [
    _row(1, "Sherlock Holmes 1939", "film", None),
    _row(2, "Sherlock Holmes 2010", "show", 12),
    _row(3, "Sherlock Holmes 1990", "music", 7),
    _row(4, "Sherlock Holmes 1945", "film", 100),
    _row(5, "Sherlock Holmes 1892", "book", 5),
    _row(6, "Sherlock Holmes 1950", "film", 0),
]


def _fresh_rows(rows):
    now = time.time()
    return [{**row, "seeders_observed_at": now if row.get("seeders") is not None else None}
            for row in rows]


class FixtureProvider:
    """A read-only magnet discovery provider: magnet search only, no YouTube, no downloads."""

    # The readiness fields the room status publishes (``portal`` reads them as flags only).
    kinds = frozenset({"magnet"})
    tools = {"magnet": "fixture"}
    probe = launcher = None

    def __init__(self) -> None:
        self.queries: list[str] = []

    def search_available(self) -> bool:
        return False

    def magnet_search_available(self) -> bool:
        return True

    def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
        self.queries.append(value)
        return _fresh_rows(FIXTURE)


def _final_event(route, payload: dict) -> None:
    """Answer the progressive search (#8679) with one final result."""
    payload = {**payload, "results": _fresh_rows(payload.get("results", [])), "seed_clock": time.time()}
    route.fulfill(content_type="text/event-stream",
                  body=f"event: final\ndata: {json.dumps(payload)}\n\nevent: done\ndata: {{}}\n\n")


def _heads(page) -> list[str]:
    return page.evaluate("[...document.querySelectorAll('#magnetResults .find-group-head')]"
                         ".map(e => e.textContent.trim())")


def _group(page, name: str):
    return page.locator("#magnetResults summary").filter(has_text=name).locator("xpath=..")


def _search(ann: Guest) -> None:
    ann.page.locator("#magnetSearch").click()
    ann.page.locator("#magnetSearchStatus").filter(has_text="catalogue results").wait_for(timeout=8000)
    # #9521 (owner, 25 Dec) removed the search-scope prose; the status still names catalogue results.
    assert "catalogue results. Copy a magnet; no qualified download worker available." \
        in ann.page.locator("#magnetSearchStatus").inner_text()


def test_find_torrent_groups_work_by_keyboard_on_a_320px_phone():
    room = Room([])
    provider = FixtureProvider()
    room.server.link_readiness_provider = provider
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 640))
            ann.open("findPanel")
            ann.page.locator("#findInput").fill("sherlock homes")
            _search(ann)
            page = ann.page
            assert page.locator("#findSubmit").inner_text() == "SmartFind"
            assert page.locator("#findSubmit").get_attribute("data-entry-action") == "true"
            assert page.locator("#youtubeSearch").inner_text() == "YouTube"
            assert page.locator("#magnetSearch").inner_text() == "Magnet"
            assert page.locator("#magnetAuto").count() == 0
            field = page.locator("#findInput").bounding_box()
            assert page.locator("#findSubmit").bounding_box()["y"] >= field["y"] + field["height"]
            assert provider.queries == ["sherlock homes"]

            # All four owner categories, in owner order, each with its count.
            assert _heads(page) == ["Books (1)", "Films (3)", "Music (1)", "TV Shows (1)"]
            films = page.locator("#magnetResults ul[aria-label='Films'] .queue-item strong")
            assert films.all_inner_texts() == ["Sherlock Holmes 1945",
                                               "Sherlock Holmes 1950",
                                               "Sherlock Holmes 1939"]
            unknown = page.locator("#magnetResults .queue-item").filter(has_text="1939")
            assert unknown.get_by_text("Seeds not measured").is_visible()
            zero = page.locator("#magnetResults .queue-item").filter(has_text="1950")
            assert zero.get_by_text("0 seeds (tracker-reported)").is_visible(), "a measured zero is not unknown"

            # Mobile: nothing in the Find pane spills sideways at 320 px.
            overflow = page.evaluate(
                "(() => { const w = document.documentElement.clientWidth;"
                " return [...document.querySelectorAll('#findPanel *')]"
                ".filter(e => e.getClientRects().length && e.getBoundingClientRect().right > w + 1)"
                ".map(e => e.id || e.className || e.tagName); })()")
            assert overflow == [], f"Find content wider than a 320px screen: {overflow}"
            assert page.evaluate("document.documentElement.scrollWidth") <= 320

            # Keyboard: Tab reaches each group heading; Enter collapses and expands it.
            films_head = page.locator("#magnetResults summary").filter(has_text="Films")
            films_head.focus()
            assert page.evaluate("document.activeElement.textContent") == "Films (3)"
            page.keyboard.press("Enter")
            films_box = films_head.locator("xpath=..")
            assert films_box.evaluate("el => el.open") is False
            assert not films.first.is_visible()
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Select all Films"
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.textContent") == "Music (1)", \
                "a collapsed group's rows must leave the tab order"
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Space")
            assert films_box.evaluate("el => el.open") is True
            assert films.first.is_visible()

            # A collapsed group stays collapsed when results arrive again.
            page.keyboard.press("Enter")
            assert films_box.evaluate("el => el.open") is False
            _search(ann)
            assert provider.queries == ["sherlock homes", "sherlock homes"]
            assert _group(page, "Films").evaluate("el => el.open") is False
            assert _group(page, "Books").evaluate("el => el.open") is True

            assert room.app.queue == [], "searching must not edit Up Next"
            # The page's own start-up reads are fine; nothing may change the host.
            assert set(room.app.actions) <= {"settings_read", "host_folders", "host_playback"}, \
                f"searching must not drive the host: {room.app.actions}"
            ann.assert_clean()
    finally:
        room.close()


def _visible_heads(page) -> list[str]:
    return page.evaluate("[...document.querySelectorAll('#magnetResults .find-group:not([hidden]) .find-group-head')]"
                         ".map(e => e.textContent.trim())")


def test_find_kind_chips_filter_loaded_torrent_groups_without_a_new_query():
    room = Room([])
    provider = FixtureProvider()
    room.server.link_readiness_provider = provider
    local: list[str] = []

    def library(text, limit):
        local.append(text)
        return iter([("results", {"groups": [], "pending_origins": []}), ("done", {})])

    room.server.library_search_stream = library
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.open("findPanel")
            page = ann.page
            page.locator("#findInput").fill("sherlock homes")
            _search(ann)
            assert _visible_heads(page) == ["Books (1)", "Films (3)", "Music (1)", "TV Shows (1)"]
            _group(page, "Music").locator("summary").click()  # collapse one group first

            films = page.locator("#findChips button[data-kind='film']")
            films.click()
            assert films.get_attribute("aria-pressed") == "true"
            assert _visible_heads(page) == ["Films (3)"]
            status = page.locator("#magnetSearchStatus")
            status.filter(has_text="3 of 6 open torrents match this filter").wait_for(timeout=8000)

            page.locator("#findChips button[data-kind='video']").click()
            assert _visible_heads(page) == []
            status.filter(has_text="No open torrents match this filter").wait_for(timeout=8000)

            page.locator("#findChips button[data-kind='video']").click()  # off again: All
            assert _visible_heads(page) == ["Books (1)", "Films (3)", "Music (1)", "TV Shows (1)"]
            status.filter(has_text="6 catalogue results").wait_for(timeout=8000)
            assert _group(page, "Music").evaluate("el => el.open") is False, "filtering keeps collapse state"
            assert provider.queries == ["sherlock homes"], "a filter change must not query providers again"
            assert local, "the local library search still ran"

            # A filter chosen before results arrive applies to them when they land.
            films.click()
            page.locator("#magnetSearch").click()
            status.filter(has_text="3 of 6 open torrents match this filter").wait_for(timeout=8000)
            assert _visible_heads(page) == ["Films (3)"]
            assert provider.queries == ["sherlock homes", "sherlock homes"]
            assert room.app.queue == [], "searching must not edit Up Next"
            ann.assert_clean()
    finally:
        room.close()


class SlowFixtureProvider(FixtureProvider):
    """Serves ``rows`` (mutable), and holds a reply until ``release`` is set when ``hold`` is on."""

    def __init__(self) -> None:
        super().__init__()
        import threading
        self.rows = [dict(row) for row in FIXTURE]
        self.hold = False
        self.release = threading.Event()

    def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
        self.queries.append(value)
        if self.hold:
            assert self.release.wait(10), "test never released the provider"
        return _fresh_rows(self.rows)


@pytest.mark.parametrize("search_button", ["magnetSearch", "findSubmit"])
def test_repeat_search_updates_seed_counts_in_place_without_losing_focus_or_state(search_button):
    room = Room([])
    provider = SlowFixtureProvider()
    room.server.link_readiness_provider = provider
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.open("findPanel")
            page = ann.page
            page.locator("#findInput").fill("sherlock homes")
            _search(ann)
            films = page.locator("#magnetResults ul[aria-label='Films'] .queue-item strong")
            assert films.all_inner_texts() == ["Sherlock Holmes 1945",
                                               "Sherlock Holmes 1950",
                                               "Sherlock Holmes 1939"]
            _group(page, "Music").locator("summary").click()  # collapsed by the user
            page.locator("#findChips button[data-kind='film']").click()  # filtered by the user
            assert _visible_heads(page) == ["Films (3)"]
            page.evaluate("document.querySelector('#magnetResults .find-group[data-kind=film]')"
                          ".dataset.probe = 'same-node'")

            # New measurements arrive: the zero-seed film now leads, the 100-seed one drops.
            for row in provider.rows:
                if row["id"] == f"{6:040x}":
                    row["seeders"] = 250
                if row["id"] == f"{4:040x}":
                    row["seeders"] = 3
            provider.hold = True
            page.locator("#" + search_button).click()
            assert page.locator("#magnetResults .queue-item").count() == 6, \
                "results stay visible while counts refresh"
            page.locator("#findChips button[data-kind='film']").click()
            page.locator("#findChips button[data-kind='film']").click()
            pending_status = page.locator("#magnetSearchStatus").inner_text()
            assert "Searching" in pending_status or "Waiting" in pending_status
            assert "previous results" in pending_status
            zero_copy = page.locator("#magnetResults .queue-item").filter(
                has_text="1950").get_by_role("button", name="Copy magnet")
            zero_copy.focus()
            page.evaluate("document.activeElement.dataset.probe = 'focused'")
            provider.release.set()
            page.locator("#magnetResults .queue-item").filter(has_text="1950") \
                .get_by_text("250 seeds").wait_for(timeout=8000)

            assert provider.queries == ["sherlock homes", "sherlock homes"]
            assert films.all_inner_texts() == ["Sherlock Holmes 1950",
                                               "Sherlock Holmes 1945",
                                               "Sherlock Holmes 1939"], \
                "rows re-rank by the fresh counts"
            assert page.locator("#magnetResults .queue-item").filter(
                has_text="1945").get_by_text("3 seeds").is_visible()
            assert page.evaluate("document.activeElement.dataset.probe") == "focused", \
                "the focused control survives a count update"
            assert page.evaluate("document.querySelector('#magnetResults .find-group[data-kind=film]')"
                                 ".dataset.probe") == "same-node", "groups update in place, not re-render"
            assert _visible_heads(page) == ["Films (3)"], "the kind filter survives a count update"
            assert _group(page, "Music").evaluate("el => el.open") is False, \
                "collapse state survives a count update"
            page.locator("#magnetSearchStatus").filter(
                has_text="3 of 6 open torrents match this filter").wait_for(timeout=8000)

            # The kept row's buttons still work after the update.
            page.keyboard.press("Enter")
            page.locator("#magnetSearchStatus").filter(
                has_text=re.compile("Magnet copied|Select and copy the magnet link")).wait_for(timeout=8000)
            # A new query is a new result set: rows are rebuilt, not merged.
            provider.hold = False
            page.locator("#findInput").fill("sherlock holmes")
            page.locator("#magnetSearch").click()
            page.locator("#magnetSearchStatus").filter(has_text="open torrents").wait_for(timeout=8000)
            assert page.evaluate("document.querySelector('#magnetResults .find-group[data-kind=film]')"
                                 ".dataset.probe") is None
            assert room.app.queue == [], "searching must not edit Up Next"
            ann.assert_clean()
    finally:
        room.close()


class FailingRefreshProvider(FixtureProvider):
    """Answers the first search, then fails: a refresh that never measured anything."""

    def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
        self.queries.append(value)
        if len(self.queries) > 1:
            raise RuntimeError("provider timed out")
        return _fresh_rows(FIXTURE)


@pytest.mark.parametrize("search_button", ["magnetSearch", "findSubmit"])
def test_failed_refresh_marks_kept_counts_as_old_and_a_filter_never_hides_it(search_button):
    room = Room([])
    provider = FailingRefreshProvider()
    room.server.link_readiness_provider = provider
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.open("findPanel")
            page = ann.page
            page.locator("#findInput").fill("sherlock homes")
            _search(ann)
            page.locator("#" + search_button).click()
            status = page.locator("#magnetSearchStatus")
            status.filter(has_text="Seed counts could not be refreshed").wait_for(timeout=8000)
            assert "from the previous search" in status.inner_text()
            assert page.locator("#magnetResults .queue-item").count() == 6, "kept rows stay visible"
            page.locator("#findChips button[data-kind='film']").click()
            status.filter(has_text="3 of 6 open torrents match this filter").wait_for(timeout=8000)
            assert "Seed counts could not be refreshed" in status.inner_text(), \
                "a filter change must not hide that the counts are old"
            page.locator("#findChips button[data-kind='film']").click()
            assert "Seed counts could not be refreshed" in status.inner_text()
            assert provider.queries == ["sherlock homes", "sherlock homes"]
            # #8679: the progressive stream has already answered 200 when the provider
            # fails, so the failure arrives in-band (asserted above). No request may fail.
            assert ann.http_errors == []
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("viewport", [(1440, 900), (320, 640)])
def test_magnet_group_rows_are_full_width_bars(viewport):
    room = Room([])
    provider = SlowFixtureProvider()
    room.server.link_readiness_provider = provider
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            ann.open("findPanel")
            page = ann.page
            page.locator("#findInput").fill("sherlock holmes")
            provider.hold = True
            page.locator("#magnetSearch").click()
            page.locator("#magnetSearchStatus").filter(
                has_text="Searching SmoothCast’s known sources").wait_for(timeout=8000)
            provider.release.set()
            films = page.locator("#magnetResults ul[aria-label='Films']")
            rows = films.locator(".queue-item")
            rows.last.wait_for()
            assert rows.count() == 3
            boxes = [row.bounding_box() for row in rows.all()]
            width = films.bounding_box()["width"]
            assert all(box["width"] >= width - 2 for box in boxes)
            assert all(a["y"] + a["height"] <= b["y"] + 1 for a, b in zip(boxes, boxes[1:]))
            if viewport[0] > 520:
                assert all(box["height"] < 120 for box in boxes)
            assert room.app.queue == []
            ann.assert_clean()
    finally:
        provider.release.set()
        room.close()


@pytest.mark.parametrize("viewport", [(1440, 900), (320, 640)])
def test_find_work_categories_stay_visible_and_compact_when_film_lookup_fails(viewport):
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            ann.open("findPanel")
            page = ann.page
            works = [{"kind": "show", "title": "Example series " + str(n)} for n in range(3)]
            page.route("**/api/search/magnets/stream", lambda route: _final_event(route, {
                "results": FIXTURE, "works": works,
                "metadata_coverage": {"film": "unavailable", "show": "searched",
                                      "music": "partial", "book": "not_searched"},
            }))
            page.locator("#findInput").fill("example")
            page.locator("#magnetSearch").click()
            catalogue = page.locator(".find-work-catalogue")
            catalogue.wait_for()
            headings = catalogue.locator(".find-work-group>.find-group-head")
            assert headings.count() == 4
            assert "live lookup unavailable" in headings.first.inner_text()
            assert catalogue.locator("details[data-kind=film]").evaluate("el => el.open") is False
            rows = catalogue.locator("details[data-kind=show] li.queue-item")
            assert rows.count() == 3
            boxes = [row.bounding_box() for row in rows.all()]
            width = catalogue.locator("details[data-kind=show] .find-list").bounding_box()["width"]
            assert all(box["width"] >= width - 2 for box in boxes)
            assert all(box["height"] <= 52 for box in boxes)
            assert all(a["y"] + a["height"] <= b["y"] + 1 for a, b in zip(boxes, boxes[1:]))
            headings.first.focus()
            page.keyboard.press("Enter")
            assert "coverage is incomplete" in catalogue.locator("details[data-kind=film]").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth") <= viewport[0]
            assert room.app.queue == []
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("viewport", [(1440, 900), (320, 640)])
def test_find_successful_film_lane_opens_film_and_keeps_empty_categories_collapsed(viewport):
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            ann.open("findPanel")
            page = ann.page
            works = [{"kind": "film", "title": "Example film", "year": 1999},
                     {"kind": "film", "title": "Postered film", "year": 2001,
                      "poster": "/api/external/artwork?token=fixture"}]
            page.route("**/api/external/artwork?token=fixture", lambda route: route.fulfill(
                status=200, content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="46" height="69"/>'))
            page.route("**/api/search/magnets/stream", lambda route: _final_event(route, {
                "results": FIXTURE, "works": works,
                "metadata_coverage": {k: "searched" for k in ("film", "show", "music", "book")},
            }))
            page.locator("#findInput").fill("example")
            page.locator("#magnetSearch").click()
            catalogue = page.locator(".find-work-catalogue")
            catalogue.wait_for()
            assert catalogue.locator(".find-work-group>.find-group-head").count() == 4
            assert catalogue.locator("details[data-kind=film]").evaluate("el => el.open") is True
            for kind in ("show", "music", "book"):
                assert catalogue.locator(f"details[data-kind={kind}]").evaluate("el => el.open") is False
            rows = catalogue.locator("details[data-kind=film] li.queue-item")
            assert rows.count() == 2 and rows.locator("img").count() == 1
            page.wait_for_function("() => [...document.querySelectorAll('.find-work-details img')].every(i => i.complete)")
            assert rows.locator("img").evaluate("i => !i.hidden && i.naturalWidth > 0")
            assert rows.locator(".find-work-noposter").count() == 1
            # #9016 (owner): a film row is one 46x69 poster tall (plus 4px padding and a 1px
            # border), with a real poster or the blank tile, so the lane stays even.
            heights = [row.bounding_box()["height"] for row in rows.all()]
            assert max(heights) - min(heights) <= 1 and max(heights) <= 80, heights
            # #8990: the generic result-title rule (1rem/1.35) must not win here; with
            # it a title that wraps on a phone no longer fits the compact row.
            title = catalogue.locator("details[data-kind=film] summary strong").first
            assert title.evaluate("el => [getComputedStyle(el).fontSize, getComputedStyle(el).lineHeight]") \
                == ["14px", "17.5px"]  # .9rem snapped to the 14px step (#9854)
            title.evaluate("el => el.innerHTML = 'Example film<br>(1999)'")  # any font: two lines
            assert rows.first.bounding_box()["height"] <= heights[0] + 1
            assert page.evaluate("document.documentElement.scrollWidth") <= viewport[0]
            ann.assert_clean()
    finally:
        room.close()


class YouTubeFixtureProvider(FixtureProvider):
    """Also answers YouTube search with one video per title; nothing leaves the host."""

    def __init__(self) -> None:
        super().__init__()
        self.youtube: list[str] = []

    def search_youtube(self, value, cancelled) -> list[dict]:
        self.youtube.append(value)
        return [{"id": f"video{len(self.youtube):06d}", "title": f"{value} (top)"}]


@contextmanager
def _host_lists(tmp_path, monkeypatch, releases=(), *, host_client=True):
    """A host, or a guest, at 320 px with the Find list tools open and a native YouTube TV."""
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    if releases:
        Store(tmp_path / "find-daily.json").write({"releases": list(releases)})
    room, provider = Room([]), YouTubeFixtureProvider()
    room.server.link_readiness_provider = provider
    room.server.is_host_client = lambda client: host_client
    room.server.youtube_queue_enabled = lambda: True
    added: list[tuple[str, str]] = []
    dispatch = room.server.dispatch

    def record(action, *args, **kwargs):
        if action != "queue_youtube":
            return dispatch(action, *args, **kwargs)
        added.append((args[0]["url"], args[0]["title"]))
        return "Added to Up Next"

    room.server.dispatch = record
    try:
        with chromium() as browser:
            host = Guest(browser, room, "Host", (320, 640))
            host.open("findPanel")
            host.page.locator("#findLists > summary").click()
            yield host, provider, added
            assert host.page.evaluate("document.documentElement.scrollWidth") <= 320
            host.assert_clean()
    finally:
        room.close()


def _list_done(page, text: str) -> None:
    page.wait_for_function("text => document.getElementById('findListStatus').textContent === text",
                           arg=text, timeout=20000)


@pytest.mark.parametrize("host_client", [True, False], ids=["host", "guest"])
def test_season_search_asks_for_each_episode_in_turn(host_client, tmp_path, monkeypatch):
    with _host_lists(tmp_path, monkeypatch, host_client=host_client) as (host, provider, added):
        page = host.page
        page.locator("#findSeasonShow").fill("Sherlock")
        page.locator("#findSeasonNumber").fill("2")
        page.locator("#findSeasonEpisodes").fill("2")
        page.locator("#findSeasonSearch").click()
        _list_done(page, "2 of 2 titles searched.")
        assert provider.queries == ["Sherlock S02E01", "Sherlock S02E02"]
        assert page.locator("#findListRows .queue-item strong").all_inner_texts() == provider.queries
        assert added == []


@pytest.mark.parametrize("host_client", [True, False], ids=["host", "guest"])
def test_new_releases_from_the_daily_check_are_searched(host_client, tmp_path, monkeypatch):
    rows = [{"title": "Fixture Release", "date": "2026-12-01"}]
    with _host_lists(tmp_path, monkeypatch, rows, host_client=host_client) as (host, provider, added):
        page = host.page
        page.locator("#findReleasesSearch").click()
        _list_done(page, "1 of 1 titles searched.")
        assert provider.queries == ["Fixture Release"]
        assert added == []


@pytest.mark.parametrize("host_client", [True, False], ids=["host", "guest"])
def test_song_list_adds_the_top_youtube_result_of_each_song(host_client, tmp_path, monkeypatch):
    with _host_lists(tmp_path, monkeypatch, host_client=host_client) as (host, provider, added):
        page = host.page
        page.locator("#findListText").fill("#EXTM3U\n#EXTINF:1,First Song\na.mp3\n#EXTINF:2,Second Song\nb.mp3")
        page.locator("#findListSongs").click()
        _list_done(page, "2 of 2 songs handled.")
        assert provider.youtube == ["First Song", "Second Song"] and provider.queries == []
        assert added == [("https://www.youtube.com/watch?v=video000001", "First Song (top)"),
                         ("https://www.youtube.com/watch?v=video000002", "Second Song (top)")]


def test_a_listed_title_adds_its_top_youtube_result_on_request(tmp_path, monkeypatch):
    with _host_lists(tmp_path, monkeypatch) as (host, provider, added):
        page = host.page
        page.locator("#findListText").fill("Nosferatu")
        page.locator("#findListSearch").click()
        _list_done(page, "1 of 1 titles searched.")
        assert added == [], "searching a list adds nothing by itself"
        page.get_by_role("button", name="Add top YouTube result for Nosferatu").click()
        page.locator("#findListRows").get_by_text("Added to Up Next: Nosferatu (top)").wait_for(timeout=8000)
        assert added == [("https://www.youtube.com/watch?v=video000001", "Nosferatu (top)")]


@pytest.mark.parametrize(("host_client", "taken"), [(True, 25), (False, 20)], ids=["host", "guest"])
def test_a_pasted_list_is_capped_at_twenty_titles_for_guests_only(host_client, taken, tmp_path, monkeypatch):
    # Listing with automatic search off shows the cap without waiting out 2 s per title.
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    find_extras.Features().save({"auto_search": False})
    with _host_lists(tmp_path, monkeypatch, host_client=host_client) as (host, provider, added):
        page = host.page
        assert page.get_by_text("Guests can list up to 20 titles at a time.").is_visible() is not host_client
        page.locator("#findListText").fill("\n".join(f"Film {n}" for n in range(25)))
        page.locator("#findListSearch").click()
        note = "" if host_client else " Only the first 20 were taken."
        _list_done(page, f"{taken} titles listed.{note}")
        assert page.locator("#findListRows .queue-item").count() == taken
        assert provider.queries == [] and added == []


@pytest.mark.parametrize("viewport", [(320, 640), (1280, 900)])
def test_progressive_find_keeps_the_visible_result_anchored(viewport):
    """#9452: actual SSE waves and final reconciliation must not move the reader."""
    import threading

    class Waves(FixtureProvider):
        def __init__(self):
            super().__init__()
            self.more = threading.Event()
            self.finish = threading.Event()
            self.rows = [_row(n, "Sintel", "film", None)
                         for n in range(1, 41)]

        def search_magnets(self, value, cancelled, on_source=None):
            self.queries.append(value)
            assert on_source is not None
            on_source("archive", self.rows[:24])
            assert self.more.wait(15), "fixture did not release the second wave"
            if cancelled():
                return []
            on_source("archive_texts", self.rows[24:])
            assert self.finish.wait(15), "fixture did not release the final answer"
            return self.rows

    provider = Waves()
    room = Room([])
    room.server.link_readiness_provider = provider
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", viewport)
            guest.open("findPanel")
            page = guest.page
            page.locator("#findInput").fill("Sintel")
            page.locator("#magnetSearch").click()
            page.wait_for_function(
                "() => document.querySelectorAll('.find-progress-results .queue-item').length === 24")
            # Scroll away from the search field before the later providers answer.
            # Select the visible row nearest the sticky masthead, as a reader would.
            anchor = page.evaluate("""() => {
                const top = document.getElementById('appBar').getBoundingClientRect().bottom;
                const rows = [...document.querySelectorAll('.find-progress-results .queue-item')];
                const target = rows[9];
                window.scrollTo(0, window.scrollY + target.getBoundingClientRect().top - top - 8);
                const candidates = rows.filter(el => {
                    const r = el.getBoundingClientRect();
                    return r.bottom > top && r.top < innerHeight;
                }).sort((a,b) => Math.abs(a.getBoundingClientRect().top-top)
                                 - Math.abs(b.getBoundingClientRect().top-top));
                const row = candidates[0];
                return {key: row.dataset.findAnchor, y: row.getBoundingClientRect().top};
            }""")
            assert anchor["key"].startswith("magnet:")
            assert page.evaluate("window.scrollY") > 0

            def position():
                return page.evaluate("""key => new Promise(resolve =>
                    requestAnimationFrame(() => requestAnimationFrame(() => {
                        const row = [...document.querySelectorAll('[data-find-anchor]')]
                            .find(el => el.dataset.findAnchor === key && el.getClientRects().length);
                        resolve(row ? row.getBoundingClientRect().top : null);
                    })))""", anchor["key"])

            provider.more.set()
            page.wait_for_function(
                "() => document.querySelectorAll('.find-progress-results .queue-item').length === 40")
            assert position() == pytest.approx(anchor["y"], abs=1)
            provider.finish.set()
            page.wait_for_function(
                "() => document.querySelectorAll('#magnetResults .queue-item').length === 40")
            assert page.locator(".find-progress-results").is_hidden()
            assert position() == pytest.approx(anchor["y"], abs=1)
            assert page.evaluate("window.scrollY") > 0
            assert provider.queries == ["Sintel"]
            assert room.app.queue == []
            guest.assert_clean()
    finally:
        provider.more.set()
        provider.finish.set()
        room.close()


@pytest.mark.parametrize("width", [320, 1280])
def test_magnet_result_count_is_visible_and_manual_searches_are_not_results(width):
    from playwright.sync_api import expect
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Find result truth", (width, 844))
            guest.open("findPanel")
            page = guest.page
            page.route("**/api/search/magnets/stream",
                       lambda route: _final_event(route, {"results": [FIXTURE[0]]}))
            page.locator("#findInput").fill("Open film")
            page.locator("#magnetSearch").click()
            expect(page.locator("#magnetLiveSummary")).to_have_text("1 magnet result")
            expect(page.locator("#magnetLiveSummary")).to_be_visible()
            expect(page.locator("#magnetResults .queue-item")).to_have_count(1)
            assert page.locator("#magnetResults").evaluate(
                "el => !!(el.compareDocumentPosition(document.getElementById('magnetManualSearches')) & Node.DOCUMENT_POSITION_FOLLOWING)")
            expect(page.locator("#magnetResults button").filter(has_text="Copy magnet")).to_be_visible()
            page.unroute("**/api/search/magnets/stream")
            page.route("**/api/search/magnets/stream", lambda route: _final_event(route, {"results": []}))
            page.locator("#findInput").fill("No fixture match")
            page.locator("#magnetSearch").click()
            expect(page.locator("#magnetLiveSummary")).to_have_text("No magnets found in automatic catalogues")
            expect(page.locator("#magnetResults .queue-item")).to_have_count(0)
            guest.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1280])
def test_magnet_panel_never_contains_online_metadata_even_when_no_hashes_return(width):
    from playwright.sync_api import expect
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Separate discovery lanes", (width, 844))
            guest.open("findPanel")
            page = guest.page
            works = [{"kind": "film", "title": "Example catalogue film", "match_rank": 1}]
            def reply(route):
                q = route.request.post_data_json["q"]
                _final_event(route, {"results": [FIXTURE[0]] if q == "mixed fixture" else [],
                                     "works": works, "metadata_coverage": {"film": "searched"}})
            page.route("**/api/search/magnets/stream", reply)
            panel = page.locator("#magnetResultsPanel")
            for query, count in (("metadata only", 0), ("mixed fixture", 1)):
                page.locator("#findInput").fill(query)
                page.locator("#magnetSearch").click()
                expect(page.locator(".find-work-catalogue")).to_be_visible()
                expect(panel.locator("#magnetResults .queue-item")).to_have_count(count)
                expect(panel.locator(".find-work-catalogue,.find-work-group,.find-watch,#magnetManualSearches,.find-kind")).to_have_count(0)
                expect(page.locator("#magnetLiveSummary")).to_have_text(
                    "1 magnet result" if count else "No magnets found in automatic catalogues")
                assert page.locator(".find-work-catalogue").evaluate(
                    "el => !document.getElementById('magnetResultsPanel').contains(el)")
                assert page.locator("#magnetManualSearches").evaluate(
                    "el => !document.getElementById('magnetResultsPanel').contains(el)")
            page.locator("#findInput").fill("New unsubmitted query")
            expect(page.locator(".find-work-catalogue")).to_be_hidden()
            expect(page.locator("#magnetManualSearches")).to_be_hidden()
            expect(page.locator("#findOnlineOffers")).to_be_hidden()
            guest.assert_clean()
    finally:
        room.close()


def test_a_reviewed_find_from_a_fake_torznab_indexer_reaches_the_queue_request(monkeypatch, tmp_path):
    """Real Find route, search, enrolment, transport and catalogue; only the peers are fake (#9184)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from urllib.parse import parse_qs, urlsplit

    import link_acquisition
    from magnet_catalogue import Catalogue
    from test_add_queue_find_controls import _click_enabled, _enable_downloads
    import paths
    from torznab_enrollment import Enrollment, Registry
    from torznab_transport import LocalEndpoint

    listed, unlisted = "a" * 40, "c" * 40
    asked: list[tuple[str, dict]] = []
    caps = (b'<caps><searching><search available="yes" supportedParams="q"/></searching>'
            b'<categories><category id="2000" name="Movies"/><category id="4000" name="PC"/>'
            b'</categories></caps>')
    items = "".join(f'<item><title>Indexer words</title><link>http://127.0.0.1:1/never</link>'
                    f'<torznab:attr name="infohash" value="{h}"/></item>' for h in (unlisted, listed))
    feed = ('<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
            f'{items}</channel></rss>').encode()

    class Indexer(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            asked.append((url.path, params))
            body = caps if params["t"] == ["caps"] else feed
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path)
    policy = {**magnet_sources.DEFAULT_POLICY, "archive": True, "archive_texts": False, "webtorrent": False}
    monkeypatch.setattr(magnet_sources.Policy, "read", lambda self: policy)
    monkeypatch.setattr(link_acquisition, "_archive_search_results", lambda *_: [])
    catalogue = Catalogue(tmp_path / "magnet-catalogue" / "catalogue.sqlite")
    assert catalogue.observe("archive", [{"id": listed, "title": "Open film", "size": 42,
                                          "license": "https://creativecommons.org/licenses/by/3.0/"}]) == 1
    indexer = ThreadingHTTPServer(("127.0.0.1", 0), Indexer)
    threading.Thread(target=indexer.serve_forever, daemon=True).start()
    registry = Registry(tmp_path / "private-torznab" / "endpoints.json")
    registry.replace((Enrollment(LocalEndpoint("prowlarr", "7", indexer.server_address[1], "x" * 32), True),))

    class TorznabProvider(FixtureProvider):
        def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
            # No retained lane is passed, so a shown row can only be the indexer's corroboration.
            return link_acquisition._archive_search_command(
                "launcher", "curl", value, cancelled, policy=policy, on_source=on_source,
                indexer_registry=registry)

    room = Room([])
    room.server.link_readiness_provider = TorznabProvider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    queued: list[dict] = []
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1180, 900))

            def accept(route):
                if route.request.method != "POST":
                    return route.fallback()
                queued.append(route.request.post_data_json)
                route.fulfill(content_type="application/json", body='{"message": "Download requested."}')

            ann.page.route(re.compile(r".*/api/link-jobs$"), accept)
            ann.open("findPanel")
            _enable_downloads(ann.page)  # before rendering: a row drawn without a worker stays disabled
            ann.page.locator("#findInput").fill("open film")
            ann.page.locator("#magnetSearch").click()
            row = ann.page.locator("#magnetResults .queue-item").filter(has_text="Open film")
            row.wait_for(state="attached", timeout=8000)
            button = row.locator(".queue-actions button.tiny:not(.secondary)")
            _click_enabled(button)
            wait_until(lambda: queued, "the queue request", pump=ann.page)
            assert [job["url"] for job in queued] == ["magnet:?xt=urn:btih:" + listed]
            assert "Indexer words" not in ann.page.locator("#magnetResults").inner_text()
            searches = [params for _, params in asked if params["t"] == ["search"]]
            assert {path for path, _ in asked} == {"/7/api"}
            assert searches[0]["q"] == ["open film"] and searches[0]["cat"] == ["2000"]
            ann.assert_clean()
    finally:
        room.close()
        indexer.shutdown()
        indexer.server_close()
