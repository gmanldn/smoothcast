"""People (Room) pane in a real headless browser (#6635).

Ann sits alone, Ben joins and renames himself, then leaves. Ann's roster must show the honest empty
state, Ben as an online guest, his new name, then away, then his departure, with the Recent list narrating
it, and no console error. Production room page; no receiver or real media.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

CARDS = """() => [...document.querySelectorAll('#people > *')].map(c => ({
  text: c.textContent.replace(/\\s+/g, ' ').trim(), offline: c.classList.contains('offline')}))"""
RECENT = "() => [...document.querySelectorAll('#roomRecent li')].map(li => li.textContent)"


def _cards(page) -> list[dict]:
    return page.evaluate(CARDS)


def test_people_roster_follows_join_rename_and_departure(monkeypatch):
    import portal_room
    monkeypatch.setattr(portal_room, "ONLINE_SECONDS", 8.0)  # a closed tab reads as away in seconds, not 45
    monkeypatch.setattr(portal_room, "LEAVE_SECONDS", 25.0)  # and leaves the roster soon after, not in 5 minutes
    room = Room([])
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: True  # the role is fixed at login
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("peoplePanel")
            page = ann.page
            page.locator("#people > *").first.wait_for(timeout=10000)
            alone = _cards(page)
            assert len(alone) == 1 and "Ann (you)" in alone[0]["text"], alone
            assert page.locator("#peopleEmpty").is_visible()

            room.server.is_host_client = lambda client: False
            ben = Guest(browser, room, "Ben", (1280, 900))
            page.locator("#people > *").nth(1).wait_for(timeout=10000)
            both = _cards(page)
            assert len(both) == 2, both
            ben_card = next(c for c in both if "Ben" in c["text"])
            assert "Guest" in ben_card["text"] and "Online" in ben_card["text"], ben_card
            assert "(you)" not in ben_card["text"] and not ben_card["offline"], ben_card
            page.locator("#peopleEmpty").wait_for(state="hidden")
            page.locator("#roomRecent li").filter(has_text="Ben joined").wait_for(timeout=10000)
            assert page.locator("#roomRecentEmpty").is_hidden()

            ben.open("advancedPanel")
            ben.page.locator("#displayName").fill("Benny")
            ben.page.locator("#saveDisplayName").click()
            ben.page.locator("#profileStatus").filter(has_text="Display name updated.").wait_for(timeout=10000)
            page.wait_for_function(
                "() => [...document.querySelectorAll('#people > *')].some(c => c.textContent.includes('Benny'))",
                timeout=10000)
            renamed = _cards(page)
            assert len(renamed) == 2 and not any("Ben " in c["text"] + " " for c in renamed
                                                 if "Benny" not in c["text"]), renamed

            ben.context.close()
            page.locator("#people .room-card.offline").filter(has_text="Benny").wait_for(timeout=25000)
            away = next(c for c in _cards(page) if "Benny" in c["text"])
            assert "Away" in away["text"] and "Online" not in away["text"], away
            assert not page.locator("#roomRecent li").filter(has_text="Benny left").count()
            page.wait_for_function("() => document.querySelectorAll('#people > *').length === 1", timeout=45000)
            left = _cards(page)
            assert "Ann (you)" in left[0]["text"] and "Benny" not in left[0]["text"], left
            page.locator("#peopleEmpty").wait_for(state="visible")
            page.locator("#roomRecent li").filter(has_text="Benny left").wait_for(timeout=10000)
            ann.assert_clean()
    finally:
        room.close()
