"""Find source pills include, exclude and report each source (#10133); fake YouTube provider only."""

from __future__ import annotations

import pytest

from test_portal_live_external import ExternalRoom, sync_playwright


def _rows(count: int) -> list[dict]:
    return [{"id": f"video{n:06d}", "title": f"Video {n}"} for n in range(count)]


class Provider:
    kinds = frozenset({"youtube"})
    tools = {"youtube": "fixture"}
    probe = launcher = None

    def __init__(self):
        self.asked = []

    def search_available(self) -> bool:
        return True

    def search_youtube(self, value, cancelled, offset=0) -> list[dict]:
        self.asked.append(value)
        return _rows(4)


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            instance = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        yield instance
        instance.close()


def _room():
    room, provider = ExternalRoom(), Provider()
    room.rig.server.link_readiness_provider = provider
    room.rig.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    return room, provider


def _open(context, room):
    page = context.new_page()
    page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
    if page.locator("#loginForm").is_visible():
        page.locator("#name").fill("Owner")
        page.locator("#loginForm button").click()
    page.locator("#dashboard").wait_for()
    page.locator('nav a[href="#findPanel"]').click()
    page.locator("#findInput").wait_for()
    page.wait_for_function("() => linkCapabilities.youtube_search === true")
    return page


def _pills(page):
    return page.evaluate(
        "() => Object.fromEntries([...document.querySelectorAll('#findSourcePills button')]"
        ".map(b => [b.id, [b.getAttribute('aria-pressed'), b.dataset.state, b.dataset.note || '']]))")


def _choose(page, box, on):
    if page.locator("#findInfoPop").is_hidden():
        page.locator("#findInfo").click()
    page.locator(box).set_checked(on)
    page.keyboard.press("Escape")


def _record_searches(page):
    """Note each online search as the page sends it: a send follows its click at once, so none can be late."""
    page.evaluate("""() => {
        const send = window.fetch;
        window.searchesSent = [];
        window.fetch = (...args) => {
            const path = String(args[0]);
            if (/^\\/api\\/search\\/(youtube|magnets)/.test(path)) window.searchesSent.push(path);
            return send(...args);
        };
    }""")


def _sent(page):
    """The searches sent so far, once the page has painted twice since the last action."""
    return page.evaluate("() => new Promise(done => requestAnimationFrame(() => "
                         "requestAnimationFrame(() => done(window.searchesSent))))")


def test_two_online_pills_start_included_in_magnet_youtube_order(browser):
    room, _provider = _room()
    try:
        context = browser.new_context(viewport={"width": 1180, "height": 900})
        page = _open(context, room)
        assert list(_pills(page)) == ["magnetSearch", "youtubeSearch"]
        assert all(state[0] == "true" for state in _pills(page).values())
        assert page.locator("#youtubeSearch").inner_text() == "YouTube"
        page.locator("#findInfo").click()
        assert page.locator("#findUseMagnet").is_checked() and page.locator("#findUseYoutube").is_checked()
        sizes = page.evaluate("() => [...document.querySelectorAll('#findSourceChoices label')].map(l => l.offsetHeight)")
        assert sizes and min(sizes) >= 44, sizes
        context.close()
    finally:
        room.close()


def test_smartfind_counts_results_and_an_excluded_source_gets_no_request(browser):
    room, provider = _room()
    try:
        context = browser.new_context(viewport={"width": 1180, "height": 900})
        page = _open(context, room)
        _record_searches(page)
        magnet_calls = []
        page.on("request", lambda request: magnet_calls.append(request.url) if "/api/search/magnets" in request.url else None)
        page.locator("#findInput").fill("song")
        page.locator("#findSubmit").click()
        page.locator("#youtubeResults li").nth(3).wait_for()
        page.wait_for_function("() => document.querySelector('#youtubeSearch').dataset.note === '4'")
        assert _pills(page)["youtubeSearch"] == ["true", "results", "4"]
        assert provider.asked == ["song"]
        assert sorted(path.split("/")[3] for path in _sent(page)) == ["magnets", "youtube"]
        assert magnet_calls, "SmartFind should have asked the Magnet search while it was included"

        # Unticking a source hides its results at once and keeps SmartFind away from it.
        _choose(page, "#findUseYoutube", False)
        _choose(page, "#findUseMagnet", False)
        assert page.locator("#youtubeResultsPanel").is_hidden() and page.locator("#magnetResultsPanel").is_hidden()
        assert _pills(page)["youtubeSearch"] == ["false", "off", ""] and _pills(page)["magnetSearch"][0] == "false"
        asked, streamed = list(provider.asked), len(magnet_calls)
        page.locator("#findInput").fill("other song")
        page.locator("#findSubmit").click()
        assert len(_sent(page)) == 2, "an excluded source was asked"
        assert provider.asked == asked and len(magnet_calls) == streamed
        assert page.locator("#youtubeResultsPanel").is_hidden() and page.locator("#magnetResultsPanel").is_hidden()

        # Tapping an excluded source's pill includes it again and searches it now.
        page.locator("#youtubeSearch").click()
        page.locator("#youtubeResults li").nth(3).wait_for()
        assert provider.asked == asked + ["other song"]
        assert _pills(page)["youtubeSearch"][0] == "true"
        page.locator("#findInfo").click()
        assert page.locator("#findUseYoutube").is_checked() and not page.locator("#findUseMagnet").is_checked()
        context.close()
    finally:
        room.close()


def test_a_pill_always_searches_its_source_and_never_excludes_it(browser):
    room, provider = _room()
    try:
        context = browser.new_context(viewport={"width": 390, "height": 900})
        page = _open(context, room)
        page.locator("#findInput").fill("song")
        page.locator("#youtubeSearch").click()
        page.locator("#youtubeResults li").nth(3).wait_for()
        assert provider.asked == ["song"]
        # A second tap while results are showing searches again; it is not a toggle.
        with page.expect_response("**/api/search/youtube"):
            page.locator("#youtubeSearch").click()
        page.locator("#youtubeResults li").nth(3).wait_for()
        assert provider.asked == ["song", "song"] and _pills(page)["youtubeSearch"][0] == "true"
        assert page.locator("#youtubeResultsPanel").is_visible()
        context.close()
    finally:
        room.close()


def test_choice_is_remembered_and_ticking_a_source_joins_a_search_under_way(browser):
    room, provider = _room()
    try:
        context = browser.new_context(viewport={"width": 1180, "height": 900})
        page = _open(context, room)
        _choose(page, "#findUseYoutube", False)
        page.close()
        again = _open(context, room)
        assert _pills(again)["youtubeSearch"][0] == "false" and _pills(again)["magnetSearch"][0] == "true"
        _record_searches(again)
        again.locator("#findInput").fill("song")
        # Ticking it before any search only includes it: nothing is sent until SmartFind.
        _choose(again, "#findUseYoutube", True)
        assert _sent(again) == [] and provider.asked == []
        _choose(again, "#findUseYoutube", False)
        again.locator("#findSubmit").click()
        again.locator("#magnetResultsPanel").wait_for()
        assert not [path for path in _sent(again) if "youtube" in path] and provider.asked == []
        # With a search under way for this query, ticking the source searches it too.
        _choose(again, "#findUseYoutube", True)
        again.locator("#youtubeResults li").nth(3).wait_for()
        assert provider.asked == ["song"]
        context.close()
    finally:
        room.close()
