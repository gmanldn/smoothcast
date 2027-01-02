"""The Live pane's link box beside Open & Play Locally (#9362), at desktop and phone widths.

A real room page in a headless browser; the add route is answered by ``page.route``,
so no provider, peer or download is ever contacted.
"""
from __future__ import annotations

import pytest

import portal

from test_add_queue_find_controls import MAGNET_ID, YT_ID, _enable_downloads, room_page  # noqa: F401
from test_portal_audio_tab_browser import browser  # noqa: F401

try:
    from playwright.sync_api import expect
except ImportError:
    expect = None

YOUTUBE = f"https://youtu.be/{YT_ID}"
WIDTHS = pytest.mark.parametrize("width", [1280, 390, 320])


def _open_live(page, width, youtube=True, magnet=True):
    page.set_viewport_size({"width": width, "height": 900})
    page.evaluate("location.hash = '#homePanel'")
    page.locator("#liveLinkInput").wait_for(state="visible")
    _enable_downloads(page, youtube=youtube, magnet=magnet)


def _send(page, text, how="enter"):
    page.locator("#liveLinkInput").fill(text)
    if how == "enter":
        page.locator("#liveLinkInput").press("Enter")
    else:
        page.locator("#liveLinkGo").click()


@WIDTHS
def test_enter_and_go_each_add_one_link_through_the_existing_route(room_page, width):  # noqa: F811
    page, net = room_page
    _open_live(page, width)
    net.reply("/api/link-jobs", {"message": "Download accepted"})
    _send(page, YOUTUBE)
    expect(page.locator("#liveLinkStatus")).to_have_text("Download accepted")
    expect(page.locator("#liveLinkInput")).to_have_value("")
    _send(page, f"magnet:?xt=urn:btih:{MAGNET_ID}", how="go")
    expect(page.locator("#liveLinkStatus")).to_have_text("Download accepted")
    assert [path for path, _ in net.calls] == ["/api/link-jobs"] * 2
    assert net.count("/api/link-jobs", url=YOUTUBE) == 1
    layout = page.evaluate("""() => {
      const box = id => document.getElementById(id).getBoundingClientRect();
      return {input: box('liveLinkInput'), go: box('liveLinkGo'), open: box('openLocalNow'),
              sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth};
    }""")
    assert 44 <= layout["input"]["height"] <= 48 and 44 <= layout["go"]["height"] <= 48, layout
    assert layout["go"]["width"] >= 44, layout
    assert abs(layout["input"]["height"] - layout["go"]["height"]) <= 4, layout
    # Owner, 1 January 2027 (#10652): the paste box leads, above the other ways to start something.
    assert layout["input"]["bottom"] <= layout["open"]["top"], layout
    assert layout["sideways"] == 0, layout
    # The hint is never cut off, on the narrowest phone either (#10652).
    hint = page.evaluate("""() => {
      const el = document.getElementById('liveLinkInput'), s = getComputedStyle(el);
      const pen = document.createElement('canvas').getContext('2d');
      pen.font = `${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;
      return [pen.measureText(el.placeholder).width,
              el.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight)];
    }""")
    assert hint[0] <= hint[1], hint


@WIDTHS
def test_a_bad_link_shows_its_error_and_sends_nothing(room_page, width):  # noqa: F811
    page, net = room_page
    _open_live(page, width)
    status = page.locator("#liveLinkStatus")
    for text, message in [("", "Paste a YouTube video or magnet link first."),
                          ("https://example.com/film.mp4", "This website is not supported"),
                          ("magnet:?dn=nothing", "incomplete or unsupported")]:
        _send(page, text)
        expect(status).to_be_visible()
        expect(status).to_contain_text(message)
        expect(page.locator("#liveLinkInput")).to_have_attribute("aria-invalid", "true")
    page.locator("#liveLinkInput").fill("h")
    expect(status).to_be_hidden()
    assert net.calls == []


@pytest.mark.parametrize("width", [1280, 320])
def test_a_viewer_without_download_rights_is_told_and_nothing_is_sent(room_page, width):  # noqa: F811
    page, net = room_page
    _open_live(page, width, youtube=False, magnet=False)
    _send(page, f"magnet:?xt=urn:btih:{MAGNET_ID}")
    expect(page.locator("#liveLinkStatus")).to_contain_text("BitTorrent magnets unavailable in this room.")
    expect(page.locator("#liveLinkInput")).to_have_value(f"magnet:?xt=urn:btih:{MAGNET_ID}")
    assert net.calls == []


def test_a_rejected_add_keeps_the_link_and_the_retry_reuses_its_request_id(room_page):  # noqa: F811
    page, net = room_page
    _open_live(page, 390)
    net.reply("/api/link-jobs", (400, {"error": "Guest downloads are off."}))
    _send(page, YOUTUBE)
    expect(page.locator("#liveLinkStatus")).to_have_text("Guest downloads are off.")
    expect(page.locator("#liveLinkStatus")).to_have_attribute("data-tone", "error")
    expect(page.locator("#liveLinkInput")).to_have_value(YOUTUBE)
    net.reply("/api/link-jobs", {"message": "Download accepted"})
    page.locator("#liveLinkInput").press("Enter")
    expect(page.locator("#liveLinkStatus")).to_have_text("Download accepted")
    assert len({body["request_id"] for _, body in net.calls}) == 1 and len(net.calls) == 2


def test_guests_are_served_the_box_too():
    for host in (False, True):
        assert b'id="liveLinkForm"' in portal._page(host_client=host)


@WIDTHS
def test_live_transport_skips_looper_and_outlined_scrub_bar(room_page, width):  # noqa: F811
    page, _ = room_page
    page.set_viewport_size({"width": width, "height": 900})
    page.evaluate("location.hash = '#homePanel'")
    page.locator("#seekBackTen").wait_for(state="visible")
    expect(page.locator("#npFine > summary")).to_have_text("Looper")
    seen = page.evaluate("""() => {
      const box = sel => document.querySelector(sel).getBoundingClientRect();
      const bar = getComputedStyle(document.querySelector('#playback .np-timeline'));
      const inside = id => !!document.getElementById(id).closest('#playback .np-timeline');
      return {stop: box('[data-action=stop]').bottom, back: box('#seekBackTen'), forward: box('#seekForwardTen'),
              border: bar.borderTopWidth, shadow: bar.boxShadow,
              around: ['timelineStart', 'seek', 'duration'].every(inside),
              sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth};
    }""")
    for button in (seen["back"], seen["forward"]):
        assert button["height"] >= 44 and button["width"] >= 44 and button["top"] >= seen["stop"], seen
    assert seen["border"] == "2px" and seen["shadow"] != "none" and seen["around"], seen
    assert seen["sideways"] == 0, seen
    page.locator("#npFine > summary").click()
    for ident in ("seekBackThirty", "seekForwardThirty"):
        expect(page.locator(f"#npFine #{ident}")).to_be_visible()
    assert page.locator("#npFine #toggleMute").count() == 0  # mute sits beside the volume (#9539)


def test_ten_second_skips_stay_disabled_until_seeking_is_available():
    html = portal._page(host_client=False).decode()
    skip = html.split('class="actions np-skip"', 1)[1].split("</div>", 1)[0]
    assert skip.count(" disabled ") == 2 and "seekBackTen" in skip and "seekForwardTen" in skip


@WIDTHS
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_live_primary_entry_category_retains_shared_paint(room_page, width, scheme):  # noqa: F811
    """Owner correction, 2 January 2027: paste-first does not demote the primary actions."""
    page, _ = room_page
    page.emulate_media(color_scheme=scheme)
    _open_live(page, width)
    expect(page.locator("#liveLinkGo")).to_have_text("Add")
    seen = page.evaluate("""() => {
      const paint = e => { const s = getComputedStyle(e);
        return [s.backgroundImage, s.color, s.borderTopColor]; };
      const add = document.getElementById('liveLinkGo');
      const entries = [...document.querySelectorAll('#quickCastCard .actions > [data-entry-action]')];
      return {primary: paint(add), entries: entries.map(e => {
        const disabled = e.matches(':disabled,[aria-disabled="true"]');
        return {id: e.id, disabled, paint: paint(e)};
      })};
    }""")
    assert "gradient" in seen["primary"][0], seen
    assert {"uploadCastNow", "openLocalNow", "homeAddToggle", "homeChooseScreen", "identifyExternal"} <= {
        entry["id"] for entry in seen["entries"]}
    for entry in seen["entries"]:
        if entry["disabled"]:
            assert entry["paint"][0] == "none", entry
        else:
            assert entry["paint"] == seen["primary"], entry
    page.locator("#uploadCastNow").hover()
    assert "gradient" in page.locator("#uploadCastNow").evaluate("e => getComputedStyle(e).backgroundImage")
    page.locator("#uploadCastNow").focus()
    assert "gradient" in page.locator("#uploadCastNow").evaluate("e => getComputedStyle(e).backgroundImage")


def test_smart_subtitles_does_not_break_mid_word_on_the_narrowest_phone(room_page):  # noqa: F811
    page, _ = room_page
    _open_live(page, 320)
    lines = page.evaluate("""() => {
      const button = document.getElementById('subtitlesOpen'); button.hidden = false;
      const text = button.firstChild, range = document.createRange();
      return [...text.textContent.matchAll(/\\S+/g)].map(word => {
        range.setStart(text, word.index); range.setEnd(text, word.index + word[0].length);
        return range.getClientRects().length; });
    }""")
    assert lines == [1, 1]
    assert page.evaluate("document.documentElement.scrollWidth") <= 320


@pytest.mark.parametrize("width", [390, 320])
def test_a_short_playback_state_is_a_chip_not_a_bar_on_a_phone(room_page, width):  # noqa: F811
    page, _ = room_page
    page.set_viewport_size({"width": width, "height": 900})
    page.evaluate("location.hash = '#homePanel'")
    page.locator("#state").wait_for(state="visible")
    seen = page.evaluate("""() => {
      document.getElementById('state').textContent = 'Playing';
      const chip = document.getElementById('state').getBoundingClientRect();
      const row = document.querySelector('#playback .room-heading').getBoundingClientRect();
      return {width: chip.width, gap: row.right - chip.right};
    }""")
    assert seen["width"] < 120 and abs(seen["gap"]) < 2, seen


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_missing_worker_details_are_disclosed_without_a_tall_error_column(room_page, width):  # noqa: F811
    page, net = room_page
    _open_live(page, width, youtube=False, magnet=False)
    page.evaluate("""() => {
      linkCapabilities.magnet = false;
      linkStorageAvailable = null;  // no job store: an add cannot be kept as a waiting row (#10581)
      linkOwnerEnabled = {magnet: true};
      linkLocalPrerequisites = {magnet: {engine: false, probe: true, isolation: true}};
      const input = document.getElementById('liveLinkInput');
      input.value = 'magnet:?xt=urn:btih:' + 'a'.repeat(40);
      input.dispatchEvent(new Event('input', {bubbles: true}));
      document.getElementById('liveLinkForm').requestSubmit();
    }""")
    status = page.locator("#liveLinkStatus")
    details = page.locator("#liveLinkDetails")
    expect(status).to_have_text("BitTorrent magnets unavailable in this room.")
    expect(page.locator("#liveLinkInput")).to_have_attribute("aria-invalid", "false")
    expect(details.locator("summary")).to_be_visible()
    expect(details.locator("p")).not_to_be_visible()
    layout = page.evaluate("""() => {
      const box = id => document.getElementById(id).getBoundingClientRect();
      return {feedback: box('liveLinkFeedback'), form: box('liveLinkForm'),
              card: box('quickCastCard'), sideways: document.documentElement.scrollWidth -
              document.documentElement.clientWidth};
    }""")
    assert layout["feedback"]["height"] <= 72, layout
    assert layout["form"]["width"] >= layout["card"]["width"] - 2, layout
    assert layout["sideways"] == 0, layout
    details.locator("summary").focus()
    details.locator("summary").press("Enter")
    expect(details.locator("p")).to_be_visible()
    expect(details.locator("p")).to_contain_text("aria2c")
    expect(details.locator("p")).to_contain_text("BitTorrent peer setup")
    page.locator("#liveLinkInput").fill("changed")
    expect(details).to_be_hidden()
    expect(status).to_be_hidden()
    assert net.calls == []
