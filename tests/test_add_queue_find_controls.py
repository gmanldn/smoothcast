"""Every Add-to-Up-Next and Find control, with the network mocked (#7349).

A real room page in a headless browser; every ``/api`` call the controls make is
answered by ``page.route`` so each button is driven through success, a rejected
reply, a network failure and (for library results) a duplicate. Each case asserts
exactly one request leaves the page and that the status is visible and recoverable.
No provider, catalogue, peer or download is ever contacted.

The browser-free inventory checks live in test_add_queue_find_inventory.py.
"""
from __future__ import annotations

import json
import re

import pytest

import test_add_queue_find_inventory as inventory
from test_portal_audio_tab_browser import browser  # noqa: F401
from test_portal_live_external import ExternalRoom

try:
    from playwright.sync_api import expect
except ImportError:  # static compatibility cases still collect on portable lanes
    expect = None

YT_ID = "dQw4w9WgXcQ"
MAGNET_ID = "a" * 40


def _json(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


class Net:
    """Records and scripts the calls the Find / add controls make."""

    def __init__(self, page):
        self.page = page
        self.calls: list[tuple[str, dict]] = []
        self.replies: dict[str, object] = {}
        page.route(re.compile(r".*/api/(action|link-jobs|search/youtube|search/magnets(/stream)?)$"), self._post)
        page.route(re.compile(r".*/api/search/stream\?.*"), self._stream)
        self.library_groups: list[dict] = []

    def reply(self, path, value):
        """``value``: a dict (HTTP 200), ``(status, dict)`` or the string ``"abort"``."""
        self.replies[path] = value

    def count(self, path, **match):
        return len([1 for p, b in self.calls if p == path and all(b.get(k) == v for k, v in match.items())])

    def _post(self, route):
        request = route.request
        path = request.url.split("/api", 1)[1]
        path = "/api" + path
        stream = path == "/api/search/magnets/stream"  # progressive search (#8679)
        path = path.removesuffix("/stream")
        body = request.post_data_json or {}
        if path == "/api/action" and body.get("action") not in {"queue_add_key", "play_key"}:
            return route.fallback()
        self.calls.append((path, body))
        value = self.replies.get(path, {"message": "ok"})
        if value == "abort":
            return route.abort()
        status, payload = value if isinstance(value, tuple) else (200, value)
        if stream and status == 200:
            return route.fulfill(content_type="text/event-stream",
                                 body=f"event: final\ndata: {json.dumps(payload)}\n\nevent: done\ndata: {{}}\n\n")
        return _json(route, payload, status)

    def _stream(self, route):
        data = json.dumps({"groups": self.library_groups, "pending_origins": []})
        route.fulfill(status=200, content_type="text/event-stream",
                      body=f"event: results\ndata: {data}\n\nevent: done\ndata: {{}}\n\n")


@pytest.fixture()
def room_page(browser):  # noqa: F811
    if expect is None:
        pytest.skip("requires playwright")
    room = ExternalRoom()
    context = browser.new_context(viewport={"width": 1180, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    net = Net(page)
    page.goto(f"http://{room.rig.host}/", wait_until="domcontentloaded")
    page.locator("#name").fill("Owner")
    page.locator("#loginForm button").click()
    page.locator("#dashboard").wait_for()
    yield page, net
    context.close()
    room.close()
    assert not errors, errors


def _open_find(page):
    page.evaluate("location.hash = '#findPanel'")
    page.locator("#findInput").wait_for(state="visible")


def _enable_downloads(page, youtube=True, magnet=True, storage=True):
    # The rig has no download worker, so every room state push says "magnet: False" and a
    # result rendered after one has its buttons disabled (#9117). Pin what the test asks for.
    page.evaluate("""([y, m, s]) => {
      window.testCaps = {youtube: y, magnet: m};
      if (!window.testCapsPinned) {
        window.testCapsPinned = true;
        const real = renderLinkJobs;
        renderLinkJobs = state => real({...state, link_capabilities: window.testCaps,
                                        link_search_available: true, magnet_search_available: true});
      }
      linkCapabilities = {youtube: y, magnet: m, youtube_search: true, magnet_search: true};
      linkStorageAvailable = s;
    }""", [youtube, magnet, storage])


def _click_enabled(button):
    """Click with downloads enabled in the same JS turn: the room's state poll rewrites
    ``linkCapabilities`` and would otherwise race the click."""
    button.evaluate("(el) => { linkCapabilities = {youtube: true, magnet: true, youtube_search: true,"
                    " magnet_search: true}; linkStorageAvailable = true; el.click(); }")


def _library_item(copies_online=True, **extra):
    item = {"id": "lib-1", "title": "Sherlock Holmes", "copies": [{"online": copies_online, "origin": "local"}]}
    item.update(extra)
    return item


def _search_library(page, net, items):
    net.library_groups = [{"type": "films", "items": items}]
    _open_find(page)
    page.locator("#findInput").fill("sherlock")
    page.locator("#findInput").press("Enter")
    page.locator("#findResults button").first.wait_for()


def _room_calls(net):
    """Calls that add or play. SmartFind also asks the torrent catalogues (#9145)."""
    return [(path, body) for path, body in net.calls if not path.startswith("/api/search/")]


# --- library result: Add to Up Next / Play ------------------------------------------------

def test_library_add_to_up_next_sends_one_queue_add_key_and_reports_added(room_page):
    page, net = room_page
    net.reply("/api/action", {"message": "Added to the queue."})
    _search_library(page, net, [_library_item()])
    button = page.get_by_role("button", name="Add Sherlock Holmes to Up Next")
    button.click()
    expect(button).to_have_text("Added")
    assert net.count("/api/action", action="queue_add_key", key="lib-1") == 1
    assert button.is_disabled()


def test_library_add_rejected_reply_shows_the_error_and_allows_retry(room_page):
    page, net = room_page
    net.reply("/api/action", (400, {"error": "The queue is full."}))
    _search_library(page, net, [_library_item()])
    button = page.get_by_role("button", name="Add Sherlock Holmes to Up Next")
    button.click()
    page.get_by_text("The queue is full.").wait_for()
    assert button.is_enabled()
    net.reply("/api/action", {"message": "Added to the queue."})
    button.click()
    expect(button).to_have_text("Added")
    assert net.count("/api/action", action="queue_add_key") == 2


def test_library_add_network_failure_is_recoverable(room_page):
    page, net = room_page
    net.reply("/api/action", "abort")
    _search_library(page, net, [_library_item()])
    button = page.get_by_role("button", name="Add Sherlock Holmes to Up Next")
    button.click()
    expect(button).to_be_enabled()
    assert page.locator("#findResults .field-hint").first.text_content().strip() != "Submitting request…"


def test_library_add_duplicate_offers_add_anyway_and_resends_without_the_warning(room_page):
    page, net = room_page
    net.reply("/api/action", {"message": "Already in Up Next.", "duplicate": {}})
    _search_library(page, net, [_library_item()])
    page.get_by_role("button", name="Add Sherlock Holmes to Up Next").click()
    page.get_by_role("button", name="Add anyway").click()
    page.wait_for_function("() => document.querySelectorAll('#findResults .field-hint').length > 0")
    first, second = [b for p, b in _room_calls(net)][:2]
    assert first.get("warn_duplicate") is True
    assert "warn_duplicate" not in second


def test_library_offline_copy_disables_add_and_play_with_an_explanation(room_page):
    page, net = room_page
    _search_library(page, net, [_library_item(copies_online=False)])
    for name in ("Add Sherlock Holmes to Up Next", "Play Sherlock Holmes now"):
        button = page.get_by_role("button", name=name)
        assert button.is_disabled(), name
        assert button.get_attribute("title") == "Its computer is offline"
    assert _room_calls(net) == []


# --- Find: search form, chips, reset ---------------------------------------------------------

def test_smartfind_button_below_three_characters_asks_for_more_and_sends_nothing(room_page):
    page, net = room_page
    _open_find(page)
    page.locator("#findInput").fill("ab")
    page.locator("#findSubmit").click()
    page.wait_for_function("() => /three characters/i.test(document.body.textContent)")
    assert net.count("/api/search/youtube") == 0 and net.count("/api/search/magnets") == 0


def test_find_chip_toggles_pressed_state_and_reset_clears_filters(room_page):
    page, net = room_page
    _open_find(page)
    chips = page.locator("#findChips button")
    assert chips.count() >= 2
    first = chips.first
    assert first.get_attribute("aria-pressed") == "false"
    first.click()
    assert first.get_attribute("aria-pressed") == "true"
    page.locator("#findReset").wait_for(state="visible")
    page.locator("#findReset").click()
    assert first.get_attribute("aria-pressed") == "false"
    assert page.locator("#findReset").is_hidden()


# --- Find: YouTube and magnet results ---------------------------------------------------------

def _external_results(page, net, youtube=None, magnets=None):
    net.reply("/api/search/youtube", {"results": youtube if youtube is not None else
                                      [{"id": YT_ID, "title": "A Video", "channel": "Chan", "duration": 61}]})
    net.reply("/api/search/magnets", {"results": magnets if magnets is not None else
                                      [{"id": MAGNET_ID, "title": "Open Film", "kind": "film", "source": "Fixture",
                                        "seeders": 3, "seeders_observed_at": 1_796_000_000,
                                        "seed_provenance": "observed"}]})
    _open_find(page)
    _enable_downloads(page)
    page.locator("#findInput").fill("sherlock holmes")
    page.locator("#findSubmit").click()
    page.locator("#magnetSearch").click()  # the separate "Magnet" button


def test_youtube_add_posts_one_link_job_and_reports_requested(room_page):
    page, net = room_page
    net.reply("/api/link-jobs", {"message": "Download requested; follow Queue."})
    _external_results(page, net)
    button = page.get_by_role("button", name="Add A Video to Up Next")
    button.wait_for()
    button.click()
    expect(button).to_have_text("Download requested")
    assert net.count("/api/link-jobs") == 1
    assert net.calls[-1][1]["url"] == "https://www.youtube.com/watch?v=" + YT_ID


def test_youtube_add_failure_offers_retry_then_succeeds_once(room_page):
    page, net = room_page
    net.reply("/api/link-jobs", (503, {"error": "Download worker unavailable."}))
    _external_results(page, net)
    button = page.get_by_role("button", name="Add A Video to Up Next")
    button.click()
    expect(button).to_have_text("Retry add to Up Next")
    assert button.is_enabled()
    net.reply("/api/link-jobs", {"message": "Download requested; follow Queue."})
    button.click()
    expect(button).to_have_text("Download requested")
    assert net.count("/api/link-jobs") == 2


def test_youtube_add_without_a_worker_or_storage_explains_and_sends_nothing(room_page):
    # Historical ID retained; server rejection means no job is accepted, not no HTTP request.
    page, net = room_page
    _external_results(page, net)
    button = page.get_by_role("button", name="Add A Video to Up Next")
    button.wait_for()
    # The server, not cached browser capability flags, decides admission.
    net.reply("/api/link-jobs", (503, {"error": "No eligible YouTube download worker"}))
    _enable_downloads(page, youtube=False)
    button.click()
    page.get_by_text("No eligible YouTube download worker").wait_for()
    net.reply("/api/link-jobs", (503, {"error": "Download storage is unavailable"}))
    _enable_downloads(page, storage=False)
    button.click()
    page.get_by_text("Download storage is unavailable").wait_for()
    assert net.count("/api/link-jobs") == 2
    assert button.is_enabled()
    net.reply("/api/link-jobs", {"message": "Accepted"})
    button.click()
    expect(button).to_have_text("Download requested")
    assert net.count("/api/link-jobs") == 3


def test_youtube_search_failure_is_reported_not_swallowed(room_page):
    page, net = room_page
    net.reply("/api/search/youtube", (503, {"error": "YouTube search unavailable."}))
    net.reply("/api/search/magnets", {"results": []})
    _open_find(page)
    _enable_downloads(page)
    page.locator("#findInput").fill("sherlock holmes")
    page.locator("#findSubmit").click()
    page.get_by_text("YouTube search unavailable.").wait_for()


def test_empty_magnet_results_say_why_instead_of_a_blank_box(room_page):
    page, net = room_page
    net.reply("/api/search/magnets", "abort")
    _open_find(page)
    page.locator("#findInput").fill("sherlock")
    _click_enabled(page.locator("#magnetSearch"))
    status = page.locator("#magnetSearchStatus")
    expect(status).to_have_text("Failed to fetch")
    line = page.locator("#magnetLiveSummary")  # the one visible line; the status is screen-reader only (#9451)
    expect(line).to_have_text("No magnets returned · Search incomplete: Failed to fetch")
    assert line.bounding_box()["height"] > 10  # to_be_visible accepts the 1px screen-reader box


def test_magnet_add_posts_one_link_job_with_the_canonical_magnet(room_page):
    page, net = room_page
    net.reply("/api/link-jobs", {"message": "Download requested; follow Queue."})
    _external_results(page, net)
    button = page.locator("#magnetResultsPanel .queue-actions button.tiny:not(.secondary)")
    button.wait_for()
    assert page.locator("#magnetSearchStatus").bounding_box()["height"] <= 1  # results first (#8678)
    _enable_downloads(page, magnet=False, storage=False)
    button.click()
    expect(button).to_have_text("Download requested")
    assert net.count("/api/link-jobs") == 1
    assert net.calls[-1][1]["url"] == "magnet:?xt=urn:btih:" + MAGNET_ID


@pytest.mark.parametrize("via_bar", [False, True])
def test_magnet_cast_now_confirms_the_tv_and_sends_one_ranked_request(room_page, via_bar):
    page, net = room_page
    net.reply("/api/link-jobs", {"message": "Download accepted"})
    page.route(re.compile(r".*/api/uploads/target$"),
               lambda route: _json(route, {"receiver": "TV", "target_id": "f" * 64, "active": False}))
    page.on("dialog", lambda dialog: dialog.accept())
    _external_results(page, net)
    if via_bar:
        page.locator("#magnetResultsPanel .find-pick").first.check()
        page.locator(".find-bar").get_by_role("button", name="Cast now").click()
    else:
        page.locator("#magnetResultsPanel .queue-actions").get_by_role("button", name="Cast").click()
    expect(page.locator("#magnetSearchStatus")).to_have_text(
        "Download requested; casts when ready if the TV is free.")
    assert net.count("/api/link-jobs") == 1
    intent = net.calls[-1][1]["cast_when_ready"]
    assert (intent["target"], intent["rank"]) == ("f" * 64, 0)


def test_magnet_add_failure_offers_retry_download(room_page):
    page, net = room_page
    net.reply("/api/link-jobs", (500, {"error": "Download could not start."}))
    _external_results(page, net)
    button = page.locator("#magnetResultsPanel .queue-actions button.tiny:not(.secondary)")
    button.wait_for()
    button.click()
    expect(button).to_have_text("Retry download")
    assert button.is_enabled()


def test_magnet_copy_button_never_leaves_the_user_without_the_link(room_page):
    page, net = room_page
    _external_results(page, net)
    copy = page.locator("#magnetResultsPanel button", has_text="Copy magnet")
    copy.wait_for()
    page.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true})")
    copy.click()
    field = page.get_by_label("Canonical magnet link")
    field.wait_for(state="visible")
    assert field.input_value() == "magnet:?xt=urn:btih:" + MAGNET_ID


# --- #9161: a magnet staged from another pane is revealed ---------------------------------------

_DISPATCH = """([kind, text]) => {
  const transfer = new DataTransfer();
  transfer.setData(kind === "paste" ? "text/plain" : "text/uri-list", text);
  const init = {bubbles: true, cancelable: true};
  document.body.dispatchEvent(kind === "paste" ? new ClipboardEvent("paste", {...init, clipboardData: transfer})
                                               : new DragEvent("drop", {...init, dataTransfer: transfer}));
}"""


@pytest.mark.parametrize("pane", ["", "#findPanel"], ids=["home", "find"])
@pytest.mark.parametrize("how", ["paste", "drop", "file"])
def test_a_magnet_added_from_another_pane_is_sent_once_and_says_where_it_went(room_page, pane, how):
    page, net = room_page
    magnet = "magnet:?xt=urn:btih:" + MAGNET_ID
    net.reply("/api/link-jobs", {"message": "Download requested; follow Queue."})
    page.route(re.compile(r".*/api/link-jobs/inspect$"),
               lambda route: _json(route, {"ok": True, "url": magnet, "name": "film.mkv", "size": 8}))
    # Pin readiness: the room's state poll would otherwise disable the add button mid-test.
    page.evaluate("() => { renderLinkJobs = () => {}; linkCapabilities = {magnet: true}; linkStorageAvailable = true; }")
    if pane:
        _open_find(page)
    expect(page.locator("#linkInput")).to_be_hidden()
    if how == "file":
        page.locator("#videoFile").set_input_files(
            {"name": "film.torrent", "mimeType": "application/x-bittorrent", "buffer": b"d4:infodee"})
        expect(page.locator("#dashboard")).to_have_attribute("data-room-blade", "queuePanel")
        expect(page.locator("#linkFeedback")).to_contain_text("Added to acquisition: film.mkv")
        assert net.count("/api/link-jobs") == 1
        assert net.calls[-1][1]["url"] == magnet
    else:
        page.evaluate(_DISPATCH, [how, magnet])
        # Owner, 1 January 2027: one step everywhere, and you stay where you are (#10652).
        expect(page.locator("#pasteNoticeText")).to_have_text("Download requested; follow Queue.")
        expect(page.locator("#pasteNotice")).to_be_visible()
        expect(page.locator(pane or "#homePanel")).to_be_visible()
        expect(page.locator("#queuePanel")).to_be_hidden()
        expect(page.locator("#linkInput")).to_have_value("")
        assert net.count("/api/link-jobs") == 1
        assert net.calls[-1][1]["url"] == magnet
        page.locator("#pasteNotice a").click()
        expect(page.locator("#dashboard")).to_have_attribute("data-room-blade", "queuePanel")
        expect(page.locator("#pasteNotice")).to_be_hidden()


_PASTE_INTO = """([id, text]) => {
  const clipboardData = new DataTransfer(), field = document.getElementById(id);
  clipboardData.setData("text/plain", text);
  return field.dispatchEvent(new ClipboardEvent("paste", {bubbles: true, cancelable: true, clipboardData}));
}"""


@pytest.mark.parametrize("field", ["linkInput", "liveLinkInput", "findInput"])
@pytest.mark.parametrize("url", ["https://youtu.be/dQw4w9WgXcQ", "magnet:?xt=urn:btih:" + MAGNET_ID],
                         ids=["youtube", "magnet"])
def test_pasting_into_any_link_or_find_box_adds_once_without_a_second_press(room_page, field, url):
    page, net = room_page
    net.reply("/api/link-jobs", {"message": "Download requested; follow Queue."})
    page.evaluate("() => { renderLinkJobs = () => {}; linkCapabilities = {youtube: true, magnet: true};"
                  " linkStorageAvailable = true; }")
    assert page.evaluate(_PASTE_INTO, [field, url]) is False    # handled, so the text is not also inserted
    told = {"liveLinkInput": "#liveLinkStatus", "findInput": "#pasteNoticeText"}.get(field, "#linkFeedback")
    expect(page.locator(told)).to_have_text("Download requested; follow Queue.")
    assert [(path, body["url"]) for path, body in net.calls if path == "/api/link-jobs"] == [("/api/link-jobs", url)]


# Keep the original node IDs for archived acceptance receipts.
def test_find_panel_static_controls_are_the_reviewed_set():
    inventory.assert_find_panel_static_controls_are_the_reviewed_set()


def test_every_static_find_and_link_button_has_a_type_and_an_accessible_name():
    inventory.assert_every_static_find_and_link_button_has_a_type_and_an_accessible_name()


def test_every_dynamic_add_button_sets_type_button_and_an_accessible_name():
    inventory.assert_every_dynamic_add_button_sets_type_button_and_an_accessible_name()


def test_picking_an_episode_searches_for_it_and_typing_something_else_removes_the_picker(room_page):
    page, _net = room_page
    _open_find(page)
    page.evaluate("""() => {
      window.asked = [];
      postMagnetStream = async body => {
        window.asked.push(body.q);
        const named = / S(\\d\\d)E(\\d\\d)$/.exec(body.q), show = body.q.startsWith("Example Show");
        return {results: [{id: "a".repeat(40), title: body.q + " 1080p", kind: show ? "show" : "film"}],
          ...(show ? {episode_guide: {title: "Example Show", season: named ? +named[1] : 1, episode: named ? +named[2] : 1,
            seasons: [{season: 1, episodes: [[1, "Pilot"], [2, "Second <b>part</b>"]]}, {season: 2, episodes: [[1, ""], [2, "Return"]]},
                      {season: 0, episodes: [[1, "Extras"]]}]}} : {})};
      };
    }""")
    page.locator("#findInput").fill("Example Show")
    page.evaluate("document.getElementById('magnetSearch').click()")
    season, episode, find = (page.locator(s) for s in ("#magnetSeason", "#magnetEpisode", "#magnetEpisodeFind"))
    expect(find).to_be_visible()
    assert season.locator("option").all_text_contents() == ["1", "2", "Specials"]
    assert episode.locator("option").all_text_contents() == ["1. Pilot", "2. Second <b>part</b>"]
    season.select_option("2")
    assert episode.locator("option").all_text_contents() == ["1", "2. Return"]
    episode.select_option("2")
    find.click()
    expect(page.locator("#findInput")).to_have_value("Example Show S02E02")
    expect(page.locator("#magnetResults")).to_contain_text("Example Show S02E02 1080p")
    expect(season).to_have_value("2")
    expect(episode).to_have_value("2")
    assert page.evaluate("asked") == ["Example Show", "Example Show S02E02"]
    for width in (1180, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0, width
    page.locator("#findInput").fill("Some film")
    expect(page.locator("#magnetEpisodes")).to_be_hidden()
    page.evaluate("document.getElementById('magnetSearch').click()")
    expect(page.locator("#magnetResults")).to_contain_text("Some film 1080p")
    expect(page.locator("#magnetEpisodes")).to_be_hidden()
