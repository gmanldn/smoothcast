"""Other apps' playback in the Mesh pane, in a real browser (#8567).

Loopback room, no receiver: the room reports what other apps play on the household's devices.
The host sees one compact, labelled row for each; a guest is sent none of them. The wording of
every state is tested in ``test_mesh_external_summary.py``, the feed in ``test_external_devices.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

LOUNGE = {"id": 1, "receiver": "Lounge TV", "app": "YouTube", "status": "playing",
          "title": "Harbour at Dawn, the long restored version with commentary", "observed_age_ms": 0}
KITCHEN = {"id": 2, "receiver": "Kitchen speaker", "app": "iPlayer", "status": "app_open",
           "title": None, "observed_age_ms": 0}
ROWS = """() => [...document.querySelectorAll('#meshExternalRows > li')].map(li => {
  const box = li.getBoundingClientRect(), badge = li.querySelector('.badge').getBoundingClientRect();
  return {name: li.querySelector('strong').textContent, badge: li.querySelector('.badge').textContent,
          detail: li.lastElementChild.textContent, tip: li.title, height: box.height,
          inside: box.left >= 0 && box.right <= innerWidth && badge.right <= innerWidth + 1,
          controls: li.querySelectorAll('button,a,input,select').length, mark: li.dataset.mark || ''};
})"""
HAS_ROWS = "count => document.querySelectorAll('#meshExternalRows > li').length === count"


class _HouseRoom(Room):
    """A room whose status also carries what other apps are doing."""

    def __init__(self) -> None:
        super().__init__([])
        self.devices = [LOUNGE, KITCHEN]
        status = self.app.status
        self.app.status = lambda: {**status(), "external_devices": list(self.devices)}

    def report(self, *devices) -> None:
        self.devices = list(devices)
        self.app._changed()


def _open_mesh(browser, room, *, host, width):
    room.server.is_host_client = lambda client: host
    guest = Guest(browser, room, "Host" if host else "Guest", (width, 900))
    guest.open("meshPanel")
    return guest


@pytest.mark.parametrize("width", [390, 1280])
def test_the_host_sees_one_compact_labelled_row_for_each_device_and_only_changes_repaint(width):
    room = _HouseRoom()
    try:
        with chromium() as browser:
            host = _open_mesh(browser, room, host=True, width=width)
            page = host.page
            page.wait_for_function(HAS_ROWS, arg=2)
            page.locator("#meshExternalBox").scroll_into_view_if_needed()
            assert page.get_by_role("list", name="Observed external devices, not SmoothCast nodes").is_visible()
            lounge, kitchen = rows = page.evaluate(ROWS)
            assert [row["name"] for row in rows] == ["Lounge TV", "Kitchen speaker"]
            assert lounge["detail"] == f"YouTube · Playing · {LOUNGE['title']}"
            assert kitchen["detail"] == "iPlayer · App open"
            assert "playback not confirmed" in kitchen["tip"] and "receiver's own session" in lounge["tip"]
            for row in rows:
                assert row["badge"] == "External · observed" and row["controls"] == 0, row
                assert row["inside"] and row["height"] <= 90, row
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

            # A change to one device replaces that row and leaves the other element alone.
            page.evaluate("document.querySelectorAll('#meshExternalRows > li').forEach(li => li.dataset.mark = 'kept')")
            room.report({**LOUNGE, "status": "paused"}, KITCHEN)
            page.wait_for_function("() => /Paused/.test(document.querySelector('#meshExternalRows').textContent)")
            assert [row["mark"] for row in page.evaluate(ROWS)] == ["", "kept"]
            # A device that reports nothing more leaves, and so does the empty box.
            room.report(KITCHEN)
            page.wait_for_function(HAS_ROWS, arg=1)
            assert page.evaluate(ROWS)[0]["name"] == "Kitchen speaker"
            room.report()
            page.locator("#meshExternalBox").wait_for(state="hidden")
            assert LOUNGE["title"] not in page.locator("body").inner_text()
            host.assert_clean()
    finally:
        room.close()


def test_a_guest_is_never_sent_or_shown_another_devices_activity():
    room = _HouseRoom()
    try:
        with chromium() as browser:
            guest = _open_mesh(browser, room, host=False, width=390)
            page = guest.page
            state = page.evaluate("async () => (await (await fetch('/api/status')).json()).state")
            assert "external_devices" not in state and "queue" in state
            # The guest's page has taken a later update, and still has nothing to show.
            room.app.volume = 37
            room.report({**LOUNGE, "status": "paused"}, KITCHEN)
            wait_until(lambda: page.evaluate("document.querySelector('#volume').value") == "37",
                       "the guest's page to take a later update", pump=page)
            assert page.evaluate(ROWS) == []
            assert page.locator("#meshExternalBox").is_hidden()
            assert LOUNGE["title"] not in page.content() and "Kitchen speaker" not in page.content()
            guest.assert_clean()
    finally:
        room.close()
