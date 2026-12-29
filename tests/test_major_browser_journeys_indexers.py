"""#10479: a host connects their own indexer in a real browser, and a guest searches through it.

The indexer is synthetic and on loopback. ``SMOOTHCAST_SHOTS=<folder>`` also saves the
Settings page at phone and desktop width, light and dark.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

import indexers
import magnet_sources
from browser_journeys import OPT_IN, SKIP_REASON, Room, chromium
from test_indexers import CAPS, KEY, app, status   # noqa: F401 - app is a fixture
from test_major_browser_journeys_find import FixtureProvider
from test_major_browser_journeys_settings import _join, _select_group, _settled_host

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]
SHOTS = os.environ.get("SMOOTHCAST_SHOTS", "")


@pytest.fixture
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(indexers, "HEALTH", indexers.Health())
    return tmp_path


def _open(page):
    _select_group(page, "magnetSettingsPanel")
    page.wait_for_function("() => document.getElementById('sourceSummary').textContent && !document.getElementById('magnetSettingsSave').disabled")


@pytest.mark.parametrize("width", [320, 1280])
def test_the_host_connects_changes_and_removes_an_indexer(app, private, width):   # noqa: F811
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (width, 900))
            page, said = host.page, "text => document.getElementById('indexerStatus').textContent.includes(text)"
            _open(page)
            assert "Missing: somewhere to search" in page.locator("#sourceSummary").text_content()
            page.locator("#indexerName").fill("<b>Mine</b>")
            page.locator("#indexerAddress").fill(app.url + "?apikey=" + KEY)   # a whole copied feed address
            assert page.locator("#indexerAddress").input_value() == app.url
            assert page.locator("#indexerKey").input_value() == KEY
            assert "travels unencrypted" in page.locator("#indexerAddressNote").text_content()
            app.answers["caps"] = status(401)
            page.locator("#indexerSave").click()
            page.wait_for_function(said, arg="Nothing was saved.")
            assert page.locator("#indexerRows li").count() == 0
            app.answers["caps"] = CAPS
            page.locator("#indexerSave").click()
            page.wait_for_function(said, arg="so it is saved")
            row = page.locator("#indexerRows li")
            assert row.locator("strong").text_content() == "<b>Mine</b>"      # shown as text, never as markup
            assert page.locator("#indexerKey").input_value() == "" and KEY not in page.content()
            assert "1 indexer" in page.locator("#sourceSummary").text_content()
            assert "Missing" not in page.locator("#sourceSummary").text_content().replace("Missing: the", "")
            assert row.locator(".indexer-categories input").count() == 2
            row.locator(".indexer-categories input").nth(1).uncheck()
            page.wait_for_function(said, arg="Saved for")
            row.get_by_text("Test", exact=True).click()
            page.wait_for_function(said, arg="answered")
            assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
            row.get_by_text("Change", exact=True).click()
            assert page.locator("#indexerName").input_value() == "<b>Mine</b>"
            assert page.locator("#indexerKey").input_value() == ""            # a saved key is never sent back
            page.locator("#indexerName").fill("Something else")
            asked = len(app.seen)
            page.locator("#indexerCancel").click()
            assert not page.locator("#indexerCancel").is_visible() and page.locator("#indexerName").input_value() == ""
            assert len(app.seen) == asked and indexers.Registry().read()[0].name == "<b>Mine</b>"
            row.get_by_text("Remove", exact=True).click()
            row.get_by_text("Press again to remove", exact=True).click()
            page.wait_for_function(said, arg="removed, and its key deleted")
            assert page.locator("#indexerRows li").count() == 0
            host.assert_clean()
    finally:
        room.close()


def test_a_guest_never_receives_the_indexer_settings(app, private):   # noqa: F811
    indexers.change({"action": "save", "name": "Private Name", "address": app.url, "key": KEY})
    room = Room([])
    try:
        with chromium() as browser:
            guest = _join(browser, room, "Guest", (1280, 900), host=False)
            guest.open("advancedPanel")
            page = guest.page
            assert not page.locator("#magnetSettingsPanel").is_visible()
            assert page.locator("#indexerRows li").count() == 0
            assert "Private Name" not in page.content() and KEY not in page.content()
            guest.assert_clean()
    finally:
        room.close()


@pytest.mark.skipif(not SHOTS, reason="set SMOOTHCAST_SHOTS to a folder to save the pictures")
@pytest.mark.parametrize("name,viewport", [("phone", (390, 844)), ("desktop", (1280, 900))])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_pictures_of_the_settings_page(app, private, name, viewport, theme):   # noqa: F811
    first = indexers.change({"action": "save", "name": "Prowlarr on this computer", "address": app.url, "key": KEY})
    indexers.change({"action": "save", "name": "Jackett on the shelf", "address": app.url.replace("/1/", "/2/"), "key": KEY})
    app.answers["caps"] = status(503)
    indexers.change({"action": "test", "id": indexers.Registry().read()[1].id})
    assert first["saved"]
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, viewport)
            page = host.page
            page.emulate_media(color_scheme=theme, reduced_motion="reduce")
            _open(page)
            # The room's sticky bars would cover the top of a picture this tall.
            page.evaluate("""() => { for (const el of document.querySelectorAll('body *'))
                if (['sticky', 'fixed'].includes(getComputedStyle(el).position)) el.style.position = 'static'; }""")
            page.locator("#magnetSettingsPanel").screenshot(path=str(Path(SHOTS) / f"s23-settings-{name}-{theme}.png"))
    finally:
        room.close()
