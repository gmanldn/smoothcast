"""The Mesh map includes every endpoint in the current LAN survey (#10513)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import room_survey
from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

CAST = [SimpleNamespace(name="Lounge TV", host="192.168.1.50", model="Chromecast Ultra", manufacturer="Google")]
DLNA = [SimpleNamespace(name="Bedroom Speaker", host="192.168.1.60", model="WiiM Mini")]
PEERS = [{"name": "Study computer", "url": "http://192.168.1.20:8765/", "compatible": True, "joined": True},
         {"name": "Attic computer", "url": "http://192.168.1.21:8765/", "compatible": True}]
OTHER = [SimpleNamespace(ip="192.168.1.77", hostname="<img src=x onerror=alert(1)>", type="printer")]


def _sources(room, *, scan=True):
    room.server.peer_directory = SimpleNamespace(snapshot=lambda: list(PEERS))
    room.server.survey_receivers = lambda: (list(CAST), list(DLNA))
    room.server.survey_sweeper = SimpleNamespace(enabled=scan, results=lambda: list(OTHER))


def _open(browser, room, *, host: bool, width: int):
    room.server.is_host_client = lambda _client: host
    person = Guest(browser, room, "Host" if host else "Guest", (width, 860))
    person.open("meshPanel")
    return person


@pytest.mark.parametrize("width", [320, 1280])
def test_mesh_map_shows_all_host_survey_entries_and_only_redacted_guest_entries(width):
    room = Room([])
    _sources(room)
    try:
        with chromium() as browser:
            host = _open(browser, room, host=True, width=width)
            page = host.page
            page.wait_for_function("() => document.querySelector('#meshLanSurveyGroups').textContent.includes('Bedroom Speaker')")
            survey = page.locator("#meshLanSurvey")
            assert survey.is_visible()
            assert survey.evaluate("n => n.parentElement.classList.contains('net-card')")
            text = page.locator("#meshLanSurveyGroups").inner_text()
            assert all(name in text for name in ("Study computer", "Lounge TV", "Bedroom Speaker", "<img src=x onerror=alert(1)>"))
            assert "other things this room can see" in text.lower()   # the heading is shown in capitals
            assert "On the mesh" in text and "Seen on LAN" in text and "192.168.1.77" in text
            assert page.locator("#meshLanSurveyGroups img").count() == 0
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("() => [...document.querySelectorAll('#meshLanSurveyGroups .mesh-survey-node')].every(n => {const r=n.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth})")
            host.assert_clean()

            guest = _open(browser, room, host=False, width=width)
            page = guest.page
            page.wait_for_function("() => document.querySelector('#meshLanSurveyGroups').textContent.includes('Bedroom Speaker')")
            text = page.locator("#meshLanSurveyGroups").inner_text()
            assert all(name in text for name in ("Study computer", "Lounge TV", "Bedroom Speaker"))
            assert "<img src=x onerror=alert(1)>" not in text and "other things this room can see" not in text.lower()
            assert "192.168.1." not in text and "On the mesh" in text and "Seen on LAN" in text
            assert page.locator("#meshLanSurveyGroups img").count() == 0
            guest.assert_clean()
    finally:
        room.close()


def test_mesh_survey_says_when_discovery_is_unavailable_and_when_the_host_scan_is_off():
    unavailable = Room([])
    try:
        with chromium() as browser:
            host = _open(browser, unavailable, host=True, width=390)
            page = host.page
            page.locator("#meshLanSurveyState").filter(has_text="Discovery unavailable").wait_for()
            assert "cannot tell you what is on the LAN" in page.locator("#meshLanSurveySummary").inner_text()
            assert "not because the LAN is empty" in page.locator("#meshLanSurveyGroups").inner_text()
            host.assert_clean()
    finally:
        unavailable.close()

    disabled = Room([])
    disabled.server.peer_directory = SimpleNamespace(snapshot=lambda: [])
    disabled.server.survey_receivers = lambda: ([], [])
    disabled.server.survey_sweeper = SimpleNamespace(enabled=False, results=lambda: list(OTHER))
    try:
        with chromium() as browser:
            host = _open(browser, disabled, host=True, width=390)
            page = host.page
            page.locator("#meshLanSurveyNotices").filter(has_text="Optional host scan is off").wait_for()
            assert "That does not mean there are none" in page.locator("#meshLanSurveyGroups").inner_text()
            assert "192.168.1.77" not in page.locator("#meshLanSurveyGroups").inner_text()
            host.assert_clean()
    finally:
        disabled.close()


def test_stale_lan_sightings_are_labelled_without_becoming_online():
    room = Room([])
    now = [0.0]
    peers = [{"name": "Old study computer", "url": "http://192.168.1.20:8765/", "compatible": True}]
    entries, states = room_survey.collect(peers=peers, mesh_nodes=(), receivers=([], []))
    survey = room_survey.Survey(lambda: now[0])
    survey.snapshot(lambda: (entries, states))
    now[0] = 100.0
    room.server.room_survey = survey
    room.server.peer_directory = SimpleNamespace(snapshot=lambda: [])
    room.server.survey_receivers = lambda: ([], [])
    try:
        with chromium() as browser:
            host = _open(browser, room, host=True, width=390)
            page = host.page
            page.wait_for_function("() => document.querySelector('#meshLanSurveyGroups').textContent.includes('Old study computer')")
            text = page.locator("#meshLanSurveyGroups").inner_text()
            assert "Not seen lately" in text and "2 min ago" in text
            assert "On the mesh" not in text and "Seen on LAN" in text
            host.assert_clean()
    finally:
        room.close()
