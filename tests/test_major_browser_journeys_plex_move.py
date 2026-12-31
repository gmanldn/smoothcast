"""The host moves a home from Plex in a real headless browser (#10591).

The whole way as a person goes it: choose the file, read who is who and what stays behind, move, close
the page and open it again, take it back. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

import plex_library_import
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium
from plex_library_fixture import PlexFixture, home, install
from tv_apps_store import Store

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


def _panel(page):
    """Settings, then the maintenance group: by its link on a wide screen, by the list on a phone."""
    page.locator('a[href="#advancedPanel"]:visible').first.click()
    choice = page.locator("#settingsGroupSelect")
    page.locator('#settingsJump a[href="#hostMaintenance"]').wait_for(state="attached")
    if choice.is_visible():
        choice.select_option("hostMaintenance")
    else:
        page.locator('#settingsJump a[href="#hostMaintenance"]').click()
    page.locator("#plexMove").scroll_into_view_if_needed()
    page.locator("#plexMove").wait_for(state="visible")


def _says(page, start):
    page.wait_for_function("start => document.getElementById('plexMoveStatus').textContent.startsWith(start)", arg=start)


@pytest.mark.parametrize("viewport", [(1366, 850), (390, 844)], ids=["laptop", "phone"])
def test_the_host_moves_a_home_from_plex_and_takes_it_back(tmp_path, monkeypatch, viewport):
    plex = PlexFixture(tmp_path / "plex")
    install(monkeypatch, tmp_path, home(plex))
    wrong = tmp_path / "holiday.png"
    wrong.write_bytes(b"not a database" * 99)
    room = Room([])
    try:
        with chromium() as browser:
            host = Guest(browser, room, "Owner", viewport)
            page = host.page
            _panel(page)
            page.set_input_files("#plexMoveFile", str(wrong))
            page.click("#plexMoveSend")
            _says(page, "holiday.png is not a database")

            page.set_input_files("#plexMoveFile", str(plex.save()))
            page.click("#plexMoveSend")
            _says(page, "Ready")
            people = page.locator("#plexMoveReport input").evaluate_all("all => all.map(e => e.value)")
            assert sorted(people) == ["Kid", "Owner"]
            assert page.locator("#plexMove").evaluate("e => e.scrollWidth - e.clientWidth") <= 0
            saved = tmp_path / "state" / "tv-apps.sqlite3"
            assert not saved.exists()                            # a preview writes nothing

            page.click("#plexMoveApply")
            _says(page, "Done")
            store = Store(saved)
            users = {user.name: user.id for user in store.users()}
            assert sorted(users) == ["Kid", "Owner"]
            assert all(any(play.played for play in store.plays(uid).values()) for uid in users.values())

            page.reload(wait_until="domcontentloaded")           # the state is on the computer, not in the page
            _panel(page)
            _says(page, "Done")
            page.click("#plexMoveUndo")
            _says(page, "Undone")
            assert plex_library_import.receipts(store) == [] and store.users() == []
            host.assert_clean()
    finally:
        room.close()


def test_the_host_calls_a_move_off_after_the_preview(tmp_path, monkeypatch):
    plex = PlexFixture(tmp_path / "plex")
    install(monkeypatch, tmp_path, home(plex))
    room = Room([])
    try:
        with chromium() as browser:
            host = Guest(browser, room, "Owner", (1366, 850))
            page = host.page
            _panel(page)
            page.set_input_files("#plexMoveFile", str(plex.save()))
            page.click("#plexMoveSend")
            _says(page, "Ready")
            page.click("#plexMoveCancel")
            page.locator("#plexMoveApply").wait_for(state="hidden")
            page.locator("#plexMoveSend").wait_for(state="visible")     # ready for another file
            assert page.locator("#plexMoveReport").is_hidden() and page.locator("#plexMoveUndo").is_hidden()
            assert not (tmp_path / "state" / "tv-apps.sqlite3").exists()
            host.assert_clean()
    finally:
        room.close()
