"""Resume, position and length as a real browser renders them (#9085)."""
from __future__ import annotations

import pytest

import cast_first_paint
import headless_owner
import headless_portal
from test_live_pane_contract import Room
from test_resume_timeline_move import Receiver

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # the release runner fails closed on skips
    pytest.skip("Playwright is not installed", allow_module_level=True)

DUR = 7200.0  # what the move rig's receiver reports
ORIGIN = 1800.0  # a quarter of the film

WATCH = """() => {
  window.scSeen = [];
  const read = () => window.scSeen.push([
    document.getElementById('elapsed').textContent, document.getElementById('duration').textContent,
    document.getElementById('timelineStart').textContent,
    Number(document.getElementById('seek').hidden ? document.getElementById('progress').max
                                                  : document.getElementById('seek').max)]);
  new MutationObserver(read).observe(document.getElementById('playback'),
    {subtree: true, childList: true, characterData: true, attributes: true});
  read();
}"""


class ResumedRoom(Room):
    """Serves the status documents of a real headless host over a fake receiver."""

    def __init__(self):
        self.receiver, self.work, self.patch = Receiver("fake-tv"), [], {}
        self.owner = headless_owner.HeadlessOwner(port=self.receiver, spawn=self.work.append)
        self.app = headless_portal.HeadlessPortalHost(self.owner, cfg={}, save=lambda cfg: None)
        cast_first_paint.note(self.app, "/m/film.mp4", DUR)
        super().__init__()

    def cast(self, start):
        assert self.owner.handle("play", {"media": "/m/film.mp4", "start": start})["accepted"]

    def settle(self, stream_seconds):
        """The LOAD lands and the receiver reports a paused stream second."""
        self.work.pop()()
        self.receiver.clock.observe({"player_state": "PAUSED", "current_time": stream_seconds}, True)

    def dispatch(self, action, payload):
        if action == "status":
            return {**self.app.status(), **self.patch}
        return super().dispatch(action, payload)


@pytest.fixture()
def pane():
    room = ResumedRoom()
    origin = f"http://{room.rig.host}"
    errors = []
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            except Exception as exc:  # noqa: BLE001
                pytest.skip(f"Chromium is not installed: {exc}")
            page = browser.new_context(viewport={"width": 1000, "height": 900},
                                       service_workers="block").new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Timeline")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            yield room, page
            browser.close()
    finally:
        room.close()
    assert not errors, errors


def _text(page, ident):
    return page.evaluate(f"document.getElementById('{ident}').textContent")


def _show(room, page, **patch):
    """Publish one host state and wait until the page has painted it."""
    room.patch = patch
    page.evaluate("refresh()")


def _until(page, js):
    page.wait_for_function("() => (" + js + ")", timeout=6000)


def _resumed(room, page):
    """A cast resumed at 30:00 which has played to 50:00, painted."""
    room.cast(ORIGIN)
    room.settle(1200.0)
    page.evaluate("refresh()")
    _until(page, "document.getElementById('elapsed').textContent === '50:00'")


def test_live_pane_renders_resume_position_and_length_on_the_full_axis(pane):
    room, page = pane
    _resumed(room, page)
    assert _text(page, "timelineStartLabel") == "Resume from"
    assert _text(page, "timelineStart") == "30:00"
    assert _text(page, "duration") == "2:00:00"
    assert page.locator("#seek").get_attribute("max") == str(int(DUR))
    marker = page.locator("#timelineResumeMarker").bounding_box()
    track = page.locator("#seek").bounding_box()
    assert marker and track
    assert (marker["x"] + marker["width"] / 2 - track["x"]) / track["width"] == pytest.approx(0.25, abs=0.02)
    for ident in ("timelineStartLabel", "timelineStart", "elapsed", "duration"):
        assert page.locator("#" + ident).is_visible(), ident
    assert _text(page, "liveRoomPlayback").endswith("Resume from 30:00 · Position 50:00 · Length 2:00:00")


def test_a_restart_never_rewinds_the_playhead_or_collapses_the_length(pane):
    room, page = pane
    _resumed(room, page)
    page.evaluate(WATCH)
    room.cast(3000.0)  # the same file restarted where it was
    page.evaluate("refresh()")
    _until(page, "document.getElementById('seek').disabled || document.getElementById('seek').hidden")
    room.settle(10.0)
    page.evaluate("refresh()")
    _until(page, "document.getElementById('elapsed').textContent === '50:10'")
    seen = page.evaluate("window.scSeen")
    assert {row[0] for row in seen} <= {"50:00", "50:10"}, seen
    assert all(row[1].startswith("2:00:00") for row in seen), seen
    # The restarted stream has its own requested origin: where the last one was.
    assert [row[2] for row in seen] == sorted(row[2] for row in seen), seen
    assert {row[2] for row in seen} == {"30:00", "50:00"}, seen
    assert {row[3] for row in seen} == {DUR}, seen


def test_room_screen_and_external_rows_render_their_timeline_labels(pane):
    room, page = pane
    _resumed(room, page)
    page.evaluate("location.hash = 'meshPanel'")
    _until(page, "document.getElementById('liveRoomPlayback').offsetParent !== null")
    assert "Resume from 30:00 · Position 50:00 · Length 2:00:00" in _text(page, "liveRoomPlayback")
    row = page.evaluate("""() => {
      window.scRenderScreens({screens: [{id: 1, name: 'Wall', video: true, ready: true, state: 'playing',
        title: 'Film', position: 62, duration: 2700}], queue: []});
      const info = document.querySelector('#screensList li .muted');
      return [info.textContent, info.offsetParent !== null];
    }""")
    assert row == ["Playing — Film · Position 1:02 · Length 45:00", True]
    room.patch = {"state": "EXTERNAL", "state_label": "External", "active": False,
                  "external": {"receiver": "Den TV", "app": "YouTube", "title": "Clip", "paused": False,
                               "position": 62, "duration": 0, "duration_provenance": "receiver"}}
    page.evaluate("refresh()")
    _until(page, "document.getElementById('meshExternalRows').textContent.includes('Den TV')")
    external = _text(page, "meshExternalRows")
    assert "Position 1:02" in external and "Resume from" not in external
    assert "Resume from" not in _text(page, "liveRoomPlayback")
