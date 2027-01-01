"""What a person sees while an update restarts the service (#8352, #6927).

Owner, 1 Jan 2027: if the page someone is on does not change, no splash screen is needed.
The service is really stopped and started again behind an open page, and every painted frame
is checked. Run through ``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

import contextlib
import re
import time

import pytest

from browser_journeys import SKIP_UNLESS_BROWSER_SMOKE, Guest, chromium, wait_until
from restart_room_process import RestartRoom

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser, SKIP_UNLESS_BROWSER_SMOKE]

GAP = 25.0  # seconds without a service, as measured on a real update
WORDS = "a film I was typing"
RESTARTING = {"state": "restarting", "can_update": False, "message": "Restarting", "target_version": "9.9.9"}

# One entry per change of what is painted, kept over a reload in the tab's own storage.
WATCH = """(() => {
  if (!location.origin.startsWith("http")) return;  // the empty tab before the first visit
  const KEY = "test_frames", visible = id => {
    const node = document.getElementById(id);
    if (!node) return false;
    const style = getComputedStyle(node);
    return !node.hidden && style.visibility === "visible" && style.display !== "none" && node.getClientRects().length > 0;
  };
  let last = "";
  const load = Math.random();
  const sample = () => {
    const now = {splash: visible("scBoot"), login: visible("login"), room: visible("dashboard"),
                 notice: visible("updateNotice"), strip: visible("recoveryStrip"),
                 header: visible("appBar"), load,
                 restarting: !!document.getElementById("updateBtn")?.textContent.startsWith("Restarting")};
    const key = JSON.stringify(now);
    if (key !== last) {
      last = key;
      const frames = JSON.parse(sessionStorage.getItem(KEY) || "[]");
      frames.push({...now, at: Date.now(), y: scrollY, height: document.documentElement.scrollHeight});
      sessionStorage.setItem(KEY, JSON.stringify(frames));
    }
    requestAnimationFrame(sample);
  };
  window.forgetFrames = () => { last = ""; sessionStorage.setItem(KEY, "[]"); };
  requestAnimationFrame(sample);
})()"""


# When each request of the new page started and ended, in ms after the reload began.
TIMINGS = """() => [...performance.getEntriesByType("navigation"), ...performance.getEntriesByType("resource")].map(
  e => [e.name.replace(location.origin, "").slice(0, 40), Math.round(e.startTime), Math.round(e.responseStart), Math.round(e.responseEnd)])"""


class Visit:
    """One person's open page, and everything it painted since ``mark``."""

    def __init__(self, browser, room: RestartRoom, pane: str, *, slow: bool = False) -> None:
        self.room = room
        self._browser = browser
        self.guest = Guest(self, room, "Ann", (390, 844))
        self.page = self.guest.page
        self.page.wait_for_function("() => document.getElementById('dashboard').hidden === false && lastRoom")
        if pane == "homePanel":
            self.page.evaluate("location.hash=''")
        else:
            self.guest.open(pane)
        if slow:  # a phone on ordinary Wi-Fi
            self.guest.context.new_cdp_session(self.page).send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 120, "downloadThroughput": 600_000, "uploadThroughput": 300_000})
        self.page.evaluate("forgetFrames(); window.sameDocument = true")
        self.build = self.page.evaluate("PAGE_BUILD")

    def new_context(self, **options):
        context = self._browser.new_context(**options)
        context.add_init_script(WATCH)
        return context

    def frames(self) -> list[dict]:
        return self.page.evaluate("JSON.parse(sessionStorage.getItem('test_frames'))")

    def hold(self, seconds: float) -> None:
        until = time.monotonic() + seconds
        wait_until(lambda: time.monotonic() >= until, "the hold to end", timeout=seconds + 5, pump=self.page)

    def restart(self, change: str, *, crash: bool = False, gap: float = GAP) -> None:
        """An update tells its updater, closes the room and exits at once; a crash says nothing."""
        self.room.kill() if crash else self.room.leave_for_update(RESTARTING)
        self.hold(gap)
        self.room.start(change)

    def live_again(self, *, new_build: bool) -> None:
        self.page.wait_for_function(
            "([build, changed]) => typeof statusFailures !== 'undefined' && (PAGE_BUILD !== build) === changed && !!csrf && statusFailures === 0"
            " && typeof lastRoomStatusAt !== 'undefined' && lastRoomStatusAt > Date.now() - 4000 && !document.getElementById('dashboard').hidden"
            " && !scBootPending()", arg=[self.build, new_build], timeout=45000)
        self.hold(3)  # a late splash, sign-in or second reload would come now


@contextlib.contextmanager
def _visit(tmp_path, pane: str, *, host: bool = False, slow: bool = False):
    room = RestartRoom(tmp_path, host=host)
    try:
        with chromium() as browser:
            visit = Visit(browser, room, pane, slow=slow)
            yield visit
            assert not visit.guest.errors and not visit.guest.console_errors, (
                visit.guest.errors, visit.guest.console_errors)
    finally:
        room.kill()


def _nothing_covered(frames: list[dict]) -> None:
    print("painted:", frames)
    assert not [f for f in frames if f["splash"]], frames
    assert not [f for f in frames if f["login"]], frames
    assert not [f for f in frames if f["notice"]], frames


def _blank_ms(frames: list[dict]) -> int:
    """Longest time with neither the room nor its header on screen."""
    spans = [b["at"] - a["at"] for a, b in zip(frames, frames[1:]) if not (a["room"] or a["header"])]
    return max(spans, default=0)


def _type_in_find(page) -> float:
    page.locator("#findInput").fill(WORDS)
    page.evaluate("window.scrollTo(0, 220)")
    return page.evaluate("window.scrollY")


@pytest.mark.parametrize("crash", [False, True], ids=["update", "crash"])
@pytest.mark.parametrize("host", [True, False], ids=["host", "guest"])
def test_an_identical_page_is_left_alone(tmp_path, host, crash):
    with _visit(tmp_path, "findPanel", host=host) as visit:
        scroll = _type_in_find(visit.page)
        visit.restart("none", crash=crash)
        visit.live_again(new_build=False)
        assert visit.page.evaluate("window.sameDocument === true"), "the page reloaded for nothing"
        frames = visit.frames()
        _nothing_covered(frames)
        assert all(f["room"] for f in frames), frames
        assert visit.page.locator("#findInput").input_value() == WORDS
        assert visit.page.url.endswith("#findPanel") and visit.page.evaluate("window.scrollY") == scroll
        # The update button alone says the service is restarting; only a real fault raises the strip.
        assert any(f["strip"] for f in frames) is crash, frames
        assert any(f["restarting"] for f in frames) is not crash, frames


@pytest.mark.parametrize("slow", [False, True], ids=["fast", "phone"])
def test_a_change_to_another_pane_shows_no_splash(tmp_path, slow):
    with _visit(tmp_path, "findPanel", slow=slow) as visit:
        scroll = _type_in_find(visit.page)
        visit.restart("audio")
        visit.live_again(new_build=True)
        frames = visit.frames()
        _nothing_covered(frames)
        print("blank for ms:", _blank_ms(frames), "scroll before:", scroll)
        print("requests:", visit.page.evaluate(TIMINGS))
        assert len({f["load"] for f in frames}) <= 2, ("more than one reload", frames)
        assert visit.page.locator("#errorDash").inner_text() == "", "a refresh nobody's press met says nothing"
        assert visit.page.locator("#findInput").input_value() == WORDS
        assert visit.page.url.endswith("#findPanel") and visit.page.evaluate("window.scrollY") == scroll


def test_a_change_to_the_pane_on_screen_arrives_by_itself(tmp_path):
    with _visit(tmp_path, "videoPanel", slow=True) as visit:
        visit.restart("video")
        visit.live_again(new_build=True)
        frames = visit.frames()
        print("painted:", frames, "blank for ms:", _blank_ms(frames), visit.page.evaluate(TIMINGS))
        # The control for the two tests above: a page load that covers the room is seen here.
        assert [f for f in frames if f["splash"]], frames
        assert not [f for f in frames if f["login"]], frames
        assert visit.page.url.endswith("#videoPanel")
        assert visit.page.locator("#videoPanel").get_by_text("New in this version").count() == 1


LOST_PRESS = "The page was refreshed. Your last press was not sent."


@pytest.mark.parametrize("change", ["audio", "shared"], ids=["another pane", "this pane"])
def test_a_press_refused_just_before_the_refresh_is_owned_up_to_once(tmp_path, change):
    with _visit(tmp_path, "homePanel") as visit:
        page, holding, refused = visit.page, [True], []
        play = page.locator('[data-action="play_pause"]').first
        play.wait_for(timeout=10000)
        # The press comes before any other answer tells this page about the update.
        page.route(re.compile(r"/api/(status|events|session|update)"),
                   lambda route: None if holding[0] else route.continue_())
        page.on("request", lambda request: holding.__setitem__(0, False) if request.is_navigation_request() else None)
        page.on("response", lambda response: refused.append(response.url) if response.status == 409 else None)
        visit.room.kill()
        visit.room.start(change)
        play.click(timeout=3000)
        visit.live_again(new_build=True)
        # The page's own requests may be refused as well; the press itself was, once.
        assert [url.rsplit("/", 1)[1] for url in refused].count("action") == 1, refused
        assert page.locator("#errorDash").inner_text() == LOST_PRESS and page.locator("#errorDash").is_visible()
        visit.hold(5)
        assert visit.room.actions() == [], "the refused press was sent after the refresh"
        page.reload()
        visit.live_again(new_build=True)
        assert LOST_PRESS not in page.locator("body").inner_text(), "said again after an ordinary reload"


def test_a_change_to_the_pane_on_screen_waits_for_a_link_that_was_not_sent(tmp_path):
    link = "https://example.invalid/not-sent-yet"
    with _visit(tmp_path, "homePanel") as visit:
        visit.page.locator("#liveLinkInput").fill(link)
        visit.restart("shared")
        button = visit.page.locator("#updateBtn").filter(has_text="Refresh pending")
        button.wait_for(timeout=45000)
        visit.hold(5)
        assert visit.page.evaluate("window.sameDocument === true"), "the page reloaded over an unsent link"
        assert visit.page.locator("#liveLinkInput").input_value() == link
        _nothing_covered(visit.frames())
        visit.page.locator("#liveLinkInput").fill("")
        visit.live_again(new_build=True)
        assert not [f for f in visit.frames() if f["login"]], visit.frames()


def test_a_change_to_the_pane_on_screen_keeps_the_words_being_typed(tmp_path):
    with _visit(tmp_path, "findPanel") as visit:
        _type_in_find(visit.page)
        visit.restart("shared")
        visit.live_again(new_build=True)
        frames = visit.frames()
        print("painted:", frames)
        assert not [f for f in frames if f["login"]], frames
        assert visit.page.url.endswith("#findPanel") and visit.page.locator("#findInput").input_value() == WORDS


@pytest.mark.parametrize("change", ["none", "audio"])
def test_a_press_while_the_service_is_away_says_so_and_is_never_sent_later(tmp_path, change):
    with _visit(tmp_path, "homePanel") as visit:
        play = visit.page.locator('[data-action="play_pause"]').first
        play.wait_for(timeout=10000)
        visit.room.kill()
        visit.hold(2)
        before = visit.page.locator("body").inner_text()
        play.click(timeout=3000)
        visit.hold(2)
        during = visit.page.locator("body").inner_text()
        new = [line for line in during.splitlines() if line.strip() and line not in before]
        print("said during the gap:", new)
        assert any("reach" in line or "econnect" in line for line in new), new
        visit.hold(8)
        visit.room.start(change)
        visit.live_again(new_build=change != "none")
        assert visit.room.actions() == [], "a press from before the restart was sent afterwards"
        visit.page.locator('[data-action="play_pause"]').first.click(timeout=5000)
        wait_until(lambda: visit.room.actions() == ["play_pause"], "one pause", pump=visit.page)
        visit.hold(2)
        assert visit.room.actions() == ["play_pause"]
