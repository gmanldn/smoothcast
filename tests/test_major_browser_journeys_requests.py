"""Request budget for an idle web room in a real headless browser (#3478, AGENTS.md P0).

"Bounded off-thread I/O, coalesced updates, no redundant polls": the room page must not
poll while its tab is hidden, must not stack requests to one endpoint, and must back
off while the host is unreachable. Each journey counts what the page actually sends.
Run through ``scripts/ci/major_browser_smoke.py``; skips fail the gate.
"""
from __future__ import annotations

import collections
import time

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

STREAMS = ("/api/events", "/api/mesh/events", "/api/search/stream")
HIDE = """(() => {
  Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'hidden'});
  Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});
  document.dispatchEvent(new Event('visibilitychange'));
})()"""
SHOW = """(() => {
  delete document.visibilityState; delete document.hidden;
  document.dispatchEvent(new Event('visibilitychange'));
})()"""


class Recorder:
    """Every room request the page starts, with the most in flight at once per endpoint."""

    def __init__(self, page, origin: str) -> None:
        self.origin = origin
        self.log: list[tuple[float, str]] = []
        self.live: dict[int, str] = {}
        self.most: collections.Counter = collections.Counter()
        page.on("request", self._start)
        # Answered when the headers arrive (the page's fetch resolves then); a short
        # error body the page never reads may not raise requestfinished at all.
        page.on("response", lambda response: self._end(response.request))
        page.on("requestfailed", self._end)

    def _path(self, request) -> str | None:
        if not request.url.startswith(self.origin + "/"):
            return None
        return request.url[len(self.origin):].split("?", 1)[0]

    def _start(self, request) -> None:
        path = self._path(request)
        if path is None or not path.startswith("/api/"):
            return
        key = f"{request.method} {path}"
        if request.method == "POST":
            # One POST route serves several host panels; each action is its own poller.
            try:
                action = (request.post_data_json or {}).get("action") or (request.post_data_json or {}).get("op")
            except Exception:  # noqa: BLE001 - a non-JSON body is keyed by route alone
                action = None
            if action:
                key += f" {{{action}}}"
        self.log.append((time.monotonic(), key))
        if path not in STREAMS:
            self.live[id(request)] = key
            self.most[key] = max(self.most[key], sum(1 for k in self.live.values() if k == key))

    def _end(self, request) -> None:
        self.live.pop(id(request), None)

    def window(self, page, seconds: float) -> list[tuple[float, str]]:
        start, t0 = len(self.log), time.monotonic()
        page.wait_for_timeout(seconds * 1000)
        return [(t - t0, key) for t, key in self.log[start:]]


def _counts(events) -> collections.Counter:
    return collections.Counter(key for _, key in events)


def _polls(events) -> list[tuple[float, str]]:
    return [(t, key) for t, key in events if key.split(" ", 1)[1] not in STREAMS]


@pytest.mark.parametrize("role", ["host", "guest"])
def test_idle_room_stays_inside_its_request_budget_and_is_silent_when_hidden(role):
    room = Room([])
    if role == "guest":
        room.server.is_host_client = lambda client: False
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            page = ann.page
            rec = Recorder(page, room.origin)
            ann.open("homePanel")
            page.wait_for_timeout(3000)  # start-up reads are not the idle budget

            events = rec.window(page, 40)
            visible = _counts(events)
            # Owner #4658/#4666: one healthy update GET per 5 s, not 10 s.
            # Permit the extra boundary observation; preserve the aggregate
            # budget and every other endpoint's original limit.
            update = "GET /api/update"
            assert sum(visible.values()) <= 14, f"{role} idle room too chatty: {visible}"
            assert visible[update] <= 9, f"{role} update endpoint polls too often: {visible}"
            other = {key: count for key, count in visible.items() if key != update}
            assert max(other.values(), default=0) <= 5, f"{role} one endpoint polls too often: {other}"
            times = [at for at, key in events if key == update]
            assert all(b - a >= 4.5 for a, b in zip(times, times[1:])), (
                f"{role} update polls too closely spaced: {times}")

            page.evaluate(HIDE)
            hidden = _polls(rec.window(page, 30))
            assert hidden == [], f"{role} hidden tab still polls: {hidden}"

            stacked = {key: n for key, n in rec.most.items() if n > 1}
            assert not stacked, f"{role} overlapping requests to one endpoint: {stacked}"
            ann.assert_clean()
    finally:
        room.close()


def test_every_poller_backs_off_while_the_host_is_down():
    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            page = ann.page
            rec = Recorder(page, room.origin)
            ann.open("homePanel")
            page.wait_for_timeout(3000)
            room.server.shutdown()
            room.server.server_close()
            events = _polls(rec.window(page, 95))
            per: dict[str, list[float]] = collections.defaultdict(list)
            for at, key in events:
                per[key].append(at)
            problems = []
            for key, times in per.items():
                gaps = [round(b - a, 1) for a, b in zip(times, times[1:])]
                if len(times) > 6:
                    problems.append(f"{key}: {len(times)} attempts in 95 s {gaps}")
                elif len(gaps) >= 3 and gaps[-1] < 25:
                    problems.append(f"{key}: no backoff, gaps {gaps}")
            assert not problems, "\n".join(problems)
            # Requests to a stopped host fail without a response; nothing else may have failed.
            ann.assert_clean()
    finally:
        try:
            room.close()
        except OSError:
            pass


def test_room_lock_first_load_backs_off_and_waits_while_hidden():
    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            page = ann.page
            refused: list[str] = []

            def unavailable(route):
                refused.append(route.request.url)
                route.fulfill(status=503, content_type="application/json",
                              body='{"error":"Host restarting"}')

            answered: list[int] = []
            page.on("response", lambda r: answered.append(r.status) if r.url.endswith("/api/room/access") else None)
            page.route(room.origin + "/api/room/access", unavailable)
            # Guest() returns once static markup exists, with /api/login maybe still in flight; a
            # reload then cancels the join and the lock poller never runs at all (#9972).
            page.locator("#login").wait_for(state="hidden")
            page.reload(wait_until="domcontentloaded")
            page.locator("#playbackHeading").wait_for(state="attached")
            rec = Recorder(page, room.origin)
            seen = rec.window(page, 30)
            failing = [e for e in seen if e[1] == "POST /api/room/access {status}"]
            # Which gate of the lock poller is shut, so a zero-retry failure names its cause.
            gates = page.evaluate(
                "() => ({panelHidden: document.getElementById('roomLockPanel')?.hidden,"
                " state: document.getElementById('roomLockState')?.textContent,"
                " signedOut: typeof csrf === 'undefined' || !csrf, tabHidden: document.hidden})")
            access = [e for e in seen if "/api/room/access" in e[1]]
            # Every 2 s without backoff would be 15; 2-4-8-16 s backoff is at most 5.
            assert 1 <= len(failing) <= 5, (
                f"room lock retries without backoff: {failing}; refused {len(refused)}, "
                f"gates {gates}, access requests {access}")

            page.evaluate(HIDE)
            quiet = [e for e in rec.window(page, 20) if e[1] == "POST /api/room/access {status}"]
            assert quiet == [], f"room lock polls a hidden tab: {quiet}"
            assert rec.most["POST /api/room/access {status}"] <= 1

            page.unroute(room.origin + "/api/room/access")
            page.evaluate(SHOW)
            deadline = time.monotonic() + 70
            while time.monotonic() < deadline and 200 not in answered:
                page.wait_for_timeout(500)
            assert 200 in answered, "the lock state loads once the host answers again"
            settled = len(rec.log)
            page.wait_for_timeout(6000)
            again = [key for _, key in rec.log[settled:] if key == "POST /api/room/access {status}"]
            assert again == [], "once loaded, the lock state is not polled again"
            assert ann.http_errors and set(ann.http_errors) == {"POST /api/room/access -> 503"}
            ann.http_errors.clear()
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("viewport", [(1280, 600), (390, 600)])
def test_invite_scroll_geometry_survives_transient_poll_failure_and_tab_return(viewport):
    """A temporary invitation failure cannot remove the QR or shift the scrolled card."""
    from playwright.sync_api import expect  # opt-in dependency: import only when the journey runs

    room = Room([])
    try:
        with chromium() as browser:
            context = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]},
                                          service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            online = True
            address = room.origin + "/"

            def invitation(route):
                if online:
                    route.fulfill(json={"url": address, "direct_url": address})
                else:
                    route.fulfill(status=503, json={"error": "temporary outage"})

            page.route("**/join-info.json", invitation)
            # Synthetic QR image: layout test needs decoded image dimensions,
            # not LAN interface discovery or the QR encoder's contents.
            page.route("**/join-qr.png?*", lambda route: route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144"><rect width="144" height="144"/></svg>'))
            page.goto(address, wait_until="domcontentloaded")
            page.locator("#login").wait_for(state="visible")
            page.locator("#inviteQr").wait_for(state="visible")
            page.locator("#roomInvite").scroll_into_view_if_needed()
            before = page.locator("#inviteQr").bounding_box()
            assert before
            online = False
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(page.locator("#roomLinkCopy")).to_be_disabled()
            assert page.locator("#roomLinkText").input_value() == address
            assert page.locator("#inviteQr").is_visible()
            after = page.locator("#inviteQr").bounding_box()
            assert after and (after["width"], after["height"]) == (before["width"], before["height"])
            online = True
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(page.locator("#roomLinkCopy")).to_be_enabled()
            assert page.locator("#inviteQr").is_visible()
            assert page.locator("#roomLinkText").input_value() == address

            page.locator("#name").fill("Return regression")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")
            page.evaluate(HIDE)
            page.evaluate(SHOW)
            page.locator("#dashboard").wait_for(state="visible")
            assert not page.locator("#login").is_visible()
            assert not errors, errors
            context.close()
    finally:
        room.close()
