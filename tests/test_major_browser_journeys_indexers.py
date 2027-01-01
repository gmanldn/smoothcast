"""#10479: a host connects Prowlarr, or another app, in a real browser; a guest sees none of it.

One on this computer connects by itself (#10779); one elsewhere, or another app, is typed.
Both apps are synthetic and on loopback. ``SMOOTHCAST_SHOTS=<folder>`` also saves pictures of
the empty, error and filled states at phone and desktop width.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

import indexers
import magnet_sources
import prowlarr_local
from browser_journeys import OPT_IN, SKIP_REASON, Room, chromium
from test_indexers import CAPS, KEY, app, status   # noqa: F401 - app is a fixture
from test_prowlarr import KEY as PROWLARR_KEY
from test_prowlarr import app as prowlarr_app   # noqa: F401 - a fixture
from test_prowlarr import site
from test_prowlarr_local import OTHER_KEY, open_login, write
from test_major_browser_journeys_find import FixtureProvider
from test_major_browser_journeys_settings import _join, _select_group, _settled_host

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]
SHOTS = os.environ.get("SMOOTHCAST_SHOTS", "")


@pytest.fixture
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(magnet_sources.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(indexers, "HEALTH", indexers.Health())
    monkeypatch.setattr(prowlarr_local, "_last", prowlarr_local.State())
    return tmp_path


def _open(page):
    _select_group(page, "magnetSettingsPanel")
    page.wait_for_function("() => document.getElementById('sourceSummary').textContent && !document.getElementById('magnetSettingsSave').disabled")


def _elsewhere(page):
    """Open the part for a Prowlarr on another computer, and for other apps."""
    _here(page, "not found on this computer")
    page.locator("#indexerElsewhere > summary").click()


def _here(page, words):
    page.wait_for_function("text => document.getElementById('prowlarrHere').textContent.includes(text)", arg=words)


SAID = "text => document.getElementById('indexerStatus').textContent.includes(text)"


def _visible_words(page):
    """Only what a person can read without opening, hovering or typing anything."""
    return page.locator("#indexerSection").inner_text()


@pytest.mark.parametrize("width", [320, 1280])
def test_a_host_types_the_address_of_a_prowlarr_from_an_empty_page(prowlarr_app, private, width):   # noqa: F811
    fake = prowlarr_app
    fake.sites = [site(1), site(2), site(3, protocol="usenet")]
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (width, 900))
            page = host.page
            _open(page)
            _elsewhere(page)
            words = _visible_words(page)
            for needed in ("Search with Prowlarr", "SmoothCast works without it", "Open Prowlarr in your browser",
                           "Prowlarr address", "Example: 192.168.1.20:9696",
                           "open Settings, then General", "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                           "Helps you tell them apart if you connect more than one",
                           "Living room computer", "guests never see it or the address", "Get Prowlarr for"):
                assert needed in words, needed
            for field, help_ids in (("indexerAddress", ("indexerAddressHelp", "indexerAddressNote")),
                                    ("indexerKey", ("indexerKeyHelp", "indexerKeyNote")),
                                    ("indexerName", ("indexerNameHelp",))):
                described_by = (page.locator("#" + field).get_attribute("aria-describedby") or "").split()
                for help_id in help_ids:
                    assert help_id in described_by
                    if help_id != "indexerAddressNote":
                        assert page.locator("#" + help_id).is_visible()
            # How safe the key is on its way depends on the address: nothing is claimed until one is typed.
            note = page.locator("#indexerAddressNote")
            assert note.text_content() == "" and not note.is_visible()
            for address, said in (
                    ("http://192.168.1.20:9696", "This is fine on your own home network. The key is sent without encryption, "
                                                 "so do not use it on a shared or public network."),
                    ("http://localhost:9696", "Prowlarr is on this computer, so the key never leaves it.")):
                page.locator("#indexerAddress").fill(address)               # typing sends nothing; only the button does
                assert note.is_visible() and note.inner_text() == said
            page.locator("#indexerAddress").fill("")
            assert note.text_content() == "" and not note.is_visible()
            assert "The address your browser shows when Prowlarr is open." in page.locator("#indexerAddressHelp").inner_text()
            assert "copy the box called API Key." in page.locator("#indexerKeyHelp").inner_text()
            assert "Example: Living room computer" in page.locator("#indexerNameHelp").inner_text()
            steps = page.locator("ol[data-indexer-kind=prowlarr] > li")          # numbered, each read as one sentence
            assert steps.evaluate_all("all => all.map(li => getComputedStyle(li).display)") == ["list-item"] * 4
            assert "open Settings, then General, and copy the API Key." in steps.nth(2).inner_text()
            assert "Torznab Feed" not in words and not page.locator("#indexerAddAnother").is_visible()
            assert "Missing: somewhere to search. Connect Prowlarr" in page.locator("#sourceSummary").text_content()

            def attempt(address, key, said):
                page.locator("#indexerAddress").fill(address)
                page.locator("#indexerKey").fill(key)
                page.locator("#indexerSave").click()
                page.wait_for_function(SAID, arg=said)

            attempt(PROWLARR_KEY, "", "looks like the API key")                       # the two mistakes people make
            attempt(fake.url, "f" * 32, "did not accept the API key")
            assert page.locator("#indexerAddress").input_value() == fake.url           # nothing has to be typed again
            assert page.locator("#indexerRows > li").count() == 0
            attempt(fake.url + "/settings/general", PROWLARR_KEY, "2 torrent sites found, and all of them are ticked")
            assert not page.locator("#indexerForm").is_visible() and PROWLARR_KEY not in page.content()
            row = page.locator("#indexerRows > li")
            ticks = row.locator("fieldset").first.locator("input")
            assert row.count() == 1 and ticks.count() == 2
            _here(page, "Prowlarr found on this computer and connected. 2 torrent sites.")   # the address was this computer's
            row.locator("summary").click()
            assert "2 torrent sites" in page.locator("#sourceSummary").text_content()
            ticks.nth(1).uncheck()
            page.wait_for_function(SAID, arg="1 site is ticked for Prowlarr")
            assert "1 site is not searched" in page.locator("#indexerRoom").text_content()
            page.locator("#indexerAddAnother").click()
            assert page.locator("#indexerFormTitle").text_content() == "Connect another Prowlarr"
            attempt(fake.url.replace("127.0.0.1", "localhost"), PROWLARR_KEY, "Prowlarr 2 is connected")
            assert page.locator("#indexerRows > li").count() == 2
            assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
            assert host.http_errors == ["POST /api/settings/magnets -> 400"]     # the key in the address box, refused
            host.http_errors.clear()
            host.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 1280])
def test_the_host_connects_changes_and_removes_another_app(app, private, width):   # noqa: F811
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (width, 900))
            page = host.page
            _open(page)
            _elsewhere(page)
            page.locator("#indexerOther").click()
            assert "Copy Torznab Feed" in _visible_words(page) and "Prowlarr address" not in _visible_words(page)
            page.locator("#indexerAddress").fill("http://100.64.0.1:9117/x")
            assert "Tailscale encrypts the connection itself" in page.locator("#indexerAddressNote").text_content()
            page.locator("#indexerName").fill("<b>Mine</b>")
            page.locator("#indexerAddress").fill(app.url + "?apikey=" + KEY)   # a whole copied feed address
            assert page.locator("#indexerAddress").input_value() == app.url
            assert page.locator("#indexerKey").input_value() == KEY
            assert "The app is on this computer, so the key never leaves it." == page.locator("#indexerAddressNote").text_content()
            app.answers["caps"] = status(401)
            page.locator("#indexerSave").click()
            page.wait_for_function(SAID, arg="Nothing was saved.")
            assert page.locator("#indexerRows > li").count() == 0
            app.answers["caps"] = CAPS
            page.locator("#indexerSave").click()
            page.wait_for_function(SAID, arg="so it is saved")
            row = page.locator("#indexerRows > li")
            assert row.locator("strong").text_content() == "<b>Mine</b>"      # shown as text, never as markup
            assert page.locator("#indexerKey").input_value() == "" and KEY not in page.content()
            assert row.locator(".indexer-ticks input").count() == 2
            row.locator(".indexer-ticks input").nth(1).uncheck()
            page.wait_for_function(SAID, arg="Saved for")
            row.get_by_text("Test", exact=True).click()
            page.wait_for_function(SAID, arg="answered")
            assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
            row.get_by_text("Change", exact=True).click()
            assert page.locator("#indexerName").input_value() == "<b>Mine</b>"
            assert page.locator("#indexerKey").input_value() == ""            # a saved key is never sent back
            page.locator("#indexerName").fill("Something else")
            asked = len(app.seen)
            page.locator("#indexerCancel").click()
            assert not page.locator("#indexerForm").is_visible()
            assert len(app.seen) == asked and indexers.Registry().read()[0].name == "<b>Mine</b>"
            row.get_by_text("Remove", exact=True).click()
            row.get_by_text("Press again to remove", exact=True).click()
            page.wait_for_function(SAID, arg="removed, and its key deleted")
            assert page.locator("#indexerRows > li").count() == 0 and page.locator("#indexerForm").is_visible()
            host.assert_clean()
    finally:
        room.close()


def test_a_guest_never_receives_the_indexer_settings(app, private):   # noqa: F811
    indexers.change({"action": "save", "kind": "other", "name": "Private Name", "address": app.url, "key": KEY})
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


@pytest.fixture
def data_folder(tmp_path, monkeypatch):
    """Where the synthetic Prowlarr keeps its settings file."""
    folder = tmp_path / "Prowlarr"
    monkeypatch.setattr(prowlarr_local, "places", lambda: [folder])
    return folder


@pytest.mark.parametrize("width", [320, 1280])
def test_the_prowlarr_on_this_computer_connects_by_itself_and_stays_removed(prowlarr_app, private, data_folder, width):   # noqa: F811
    fake = prowlarr_app
    fake.sites = [site(n) for n in range(1, 7)]
    write(data_folder, fake.server_port)
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (width, 900))
            page = host.page
            _open(page)
            _here(page, "Prowlarr found on this computer and connected. 6 torrent sites.")   # nothing was typed or pressed
            assert not page.locator("#indexerAddress").is_visible() and not page.locator("#prowlarrKey").is_visible()
            assert "6 torrent sites" in page.locator("#sourceSummary").text_content()
            actions = page.locator("#prowlarrActions > :visible")
            assert actions.all_inner_texts() == ["Turn off", "Remove"]
            page.locator("#prowlarrOff").click()
            _here(page, "turned off here")
            assert actions.all_inner_texts() == ["Turn on", "Remove"]
            assert page.evaluate("document.activeElement.id") == "prowlarrConnect"   # the keyboard is not lost
            page.locator("#prowlarrConnect").click()
            _here(page, "connected. 6 torrent sites.")
            page.locator("#prowlarrRemove").click()
            assert page.locator("#prowlarrRemove").inner_text() == "Press again to remove"
            page.locator("#prowlarrRemove").click()
            _here(page, "does not use the Prowlarr on this computer")
            asked = len(fake.seen)
            page.reload()
            _open(page)
            _here(page, "does not use the Prowlarr on this computer")
            assert len(fake.seen) == asked and indexers.Registry().read() == []
            assert actions.all_inner_texts() == ["Connect"]
            page.locator("#prowlarrConnect").click()
            _here(page, "connected. 6 torrent sites.")
            assert PROWLARR_KEY not in page.content()
            assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
            host.assert_clean()
    finally:
        room.close()


def test_only_the_key_is_asked_for_when_the_file_cannot_be_read(prowlarr_app, private, data_folder, monkeypatch):   # noqa: F811
    fake = prowlarr_app
    open_login(fake, monkeypatch)
    data_folder.mkdir()
    (data_folder / "config.xml").write_text("<Config")
    room = Room([])
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, (390, 844))
            page = host.page
            _open(page)
            _here(page, "SmoothCast needs its key")
            assert not page.locator("#indexerAddress").is_visible()
            page.locator("#prowlarrKey").fill(OTHER_KEY)
            page.locator("#prowlarrKeyForm button").click()
            page.wait_for_function(SAID, arg="did not accept that key")
            page.locator("#prowlarrKey").fill(PROWLARR_KEY)
            page.locator("#prowlarrKey").press("Enter")
            _here(page, "Prowlarr found on this computer and connected. 2 torrent sites.")
            assert not page.locator("#prowlarrKey").is_visible() and PROWLARR_KEY not in page.content()
            assert page.locator("#prowlarrKey").input_value() == ""
            host.assert_clean()
    finally:
        room.close()


@pytest.mark.skipif(not SHOTS, reason="set SMOOTHCAST_SHOTS to a folder to save the pictures")
@pytest.mark.parametrize("name,viewport", [("phone", (390, 844)), ("desktop", (1280, 900))])
def test_pictures_of_the_settings_page(prowlarr_app, private, data_folder, monkeypatch, name, viewport):   # noqa: F811
    fake = prowlarr_app
    names = ["Open Films Archive", "Public Domain TV", "Lecture Library", "Free Audio Shelf", "Old Newsreels", "Radio Plays"]
    room = Room([])
    room.server.link_readiness_provider = FixtureProvider()
    try:
        with chromium() as browser:
            host = _settled_host(browser, room, viewport)
            page = host.page
            page.emulate_media(color_scheme="light", reduced_motion="reduce")

            def picture(state, part="#indexerSection"):
                # The room's sticky bars would cover the top of a picture this tall.
                page.evaluate("""() => { for (const el of document.querySelectorAll('body *'))
                    if (['sticky', 'fixed'].includes(getComputedStyle(el).position)) el.style.position = 'static'; }""")
                page.locator(part).screenshot(path=str(Path(SHOTS) / f"prowlarr-{name}-{state}.png"))
                assert page.evaluate("document.documentElement.scrollWidth") <= viewport[0] + 1, state

            _open(page)
            _here(page, "not found on this computer")
            picture("1-not-found")
            fake.sites = []
            write(data_folder, fake.server_port)
            page.locator("#prowlarrCheck").click()
            _here(page, "no torrent sites yet")
            picture("2-no-sites")
            open_login(fake, monkeypatch)
            (data_folder / "config.xml").write_text("<Config")
            page.locator("#prowlarrCheck").click()
            _here(page, "needs its key")
            picture("3-needs-key")
            fake.sites = [{**site(n), "name": title} for n, title in enumerate(names, 1)]
            write(data_folder, fake.server_port)
            page.locator("#prowlarrCheck").click()
            _here(page, "connected. 6 torrent sites.")
            picture("4-connected")
            picture("5-whole-page", "#magnetSettingsPanel")
            page.locator("#indexerRows summary").click()
            page.locator("#indexerElsewhere > summary").click()
            picture("6-opened")
    finally:
        room.close()
