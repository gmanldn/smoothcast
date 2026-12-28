"""OWNER UI CONTRACT (#3254): the web live pane. Do not weaken; see docs/WEB_DESKTOP_PARITY.md.

Drives the REAL served portal page in headless Chromium against a loopback room whose
status clock, preview bridge and cover bridge are fakes. Runs by default whenever
Playwright + Chromium are installed (no opt-in); scripts/ci/major_browser_smoke.py lists it
and treats a skip as FAIL. Owner's words (verbatim) are quoted per test.
"""
from __future__ import annotations

import io
import pathlib
import time
from types import SimpleNamespace

import pytest

import portal_cover
from test_portal import PortalRig

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # the release runner fails closed on skips
    pytest.skip("Playwright is not installed", allow_module_level=True)

ART_RGB, FRAME_RGB = (20, 200, 40), (30, 40, 220)
DUR = 5400.0


def _img(rgb, fmt="JPEG", size=(120, 180)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, rgb).save(out, fmt)
    return out.getvalue()


class FakeFrames:
    def __init__(self):
        self.requests = []

    def current(self, token):
        return token == "p" * 32

    def servable(self, token, position):
        return self.current(token) and 0 <= position <= DUR

    def request(self, token, position, *, exact=False):
        self.requests.append((position, exact))
        return SimpleNamespace(position=float(position), jpeg=_img(FRAME_RGB, size=(160, 90)))


class Room:
    """A fake host: the status clock advances like a real receiver would."""

    def __init__(self):
        self.rig = PortalRig()
        self.rig.server.pin_required = False
        self.actions = []
        self.state, self.base, self.t0 = "PLAYING", 100.0, time.monotonic()
        self.kind = "local"          # local | external
        self.title = "Heat.1995.1080p.BluRay.mkv"
        self.frames = FakeFrames()
        self.art = _img(ART_RGB, "PNG")  # None = no art on disk
        self.covers = portal_cover.CoverBridge(lambda work: work(),
                                               resolve=lambda _c: portal_cover.Art(self.art, "image/png")
                                               if self.art else None)
        self.cover_id = None
        self.publish_media()
        s = self.rig.server
        s.dispatch, s.preview_bridge, s.cover_bridge = self.dispatch, self.frames, self.covers

    def publish_media(self):
        if self.kind == "local":
            title, year = portal_cover.parse_title(self.title)
            self.cover_id = self.covers.publish(portal_cover.Cover(
                pathlib.Path("/m") / self.title, title, year, False, False))
        else:
            self.cover_id = self.covers.publish(None)

    def position(self):
        return self.base + (time.monotonic() - self.t0) if self.state == "PLAYING" else self.base

    def dispatch(self, action, payload):
        if action == "status":
            local = self.kind == "local"
            parsed = portal_cover.parse_title(self.title)
            return {"title": self.title, "state": self.state, "state_label": self.state.title(), "queue": [], "active": True,
                    "session_id": "s-" + self.title, "position": self.position(),
                    "duration": DUR if local else 0, "can_seek": local,
                    "length_label": "" if local else "Live",
                    "can_preview": local, "preview_id": "p" * 32 if local else None,
                    "cover_id": self.cover_id, "cover_title": parsed[0] if local else None,
                    "cover_year": parsed[1] if local else None}
        if action in {"seek", "play_pause", "stop", "queue_play", "next", "previous", "seek_back", "seek_forward"}:
            self.actions.append((action, payload))  # transport commands only; settings reads are noise
        if action == "seek":
            self.base, self.t0 = float(payload["value"]), time.monotonic()
        elif action == "play_pause":
            self.base = self.position()
            self.t0 = time.monotonic()
            self.state = "PAUSED" if self.state == "PLAYING" else "PLAYING"
        return "accepted"

    def close(self):
        self.rig.server.shutdown()
        self.rig.server.server_close()


@pytest.fixture()
def pane():
    room = Room()
    origin = f"http://{room.rig.host}"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        except Exception as exc:  # noqa: BLE001
            room.close()
            pytest.skip(f"Chromium is not installed: {exc}")
        page = browser.new_context(viewport={"width": 1000, "height": 900}, service_workers="block").new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        page.goto(origin + "/", wait_until="domcontentloaded")
        page.locator("#name").fill("Contract")
        page.locator("#loginForm button").click()
        page.locator("#dashboard").wait_for()
        net = []
        page.on("request", lambda r: net.append(r.url.rsplit("/", 1)[-1]) if r.method == "POST" else None)
        ctx = SimpleNamespace(room=room, page=page, net=net, errors=errors)
        yield ctx
        browser.close()
    room.close()
    assert not errors, errors


def _refresh(c, until="document.getElementById('livePoster')"):
    c.page.evaluate("refresh()")


def _wait(c, js, timeout=6000):
    c.page.wait_for_function("() => (" + js + ")", timeout=timeout)  # arrow form: the page CSP forbids eval


def _kind(c):
    return c.page.evaluate("document.getElementById('livePoster').dataset.kind || ''")


def _border(c):
    return c.page.evaluate("parseFloat(getComputedStyle(document.getElementById('livePoster')).borderTopWidth)")


def _pixel(c):
    return c.page.evaluate("""(() => { const cv = document.querySelector('#livePoster canvas.on');
      if (!cv) return null; const x = cv.getContext('2d').getImageData(cv.width >> 1, cv.height >> 1, 1, 1).data;
      return [x[0], x[1], x[2]]; })()""")


def _near(px, rgb):
    return px is not None and all(abs(a - b) < 40 for a, b in zip(px, rgb))


def _load(c, **fields):
    for k, v in fields.items():
        setattr(c.room, k, v)
    c.room.publish_media()
    c.net.clear()
    _refresh(c)


def _elapsed_s(c):
    h = c.page.evaluate("document.getElementById('elapsed').textContent")
    secs = 0
    for part in h.split(":"):
        secs = secs * 60 + int(part)
    return secs


def _settle(c, position):
    """Wait on conditions, not sleeps: the scrub burst (fast then exact still) has completed.

    Returns the burst. Every request in it must be for the scrubbed position.
    """
    _wait(c, "window.scLivePoster._debug().kind === 'frame' && !window.scLivePoster._debug().frame", 10000)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        count = len(c.room.frames.requests)
        c.page.wait_for_timeout(450)  # longer than the poster's settle/retry delays
        if count and len(c.room.frames.requests) == count and any(e for _, e in c.room.frames.requests) \
                and not c.page.evaluate("window.scLivePoster._debug().frame"):
            break
    burst = list(c.room.frames.requests)
    assert burst and any(e for _, e in burst), burst
    assert all(abs(p - position) < DUR * 0.06 for p, _ in burst), burst
    return burst


def _click_seek(c, fraction):
    c.page.locator("#seek").click(position={"x": 10 + fraction * (c.page.locator("#seek").bounding_box()["width"] - 20),
                                            "y": 6})


def test_R1_live_pane_has_preview_window_start_end_and_playhead(pane):
    """R1 "I want the live pane to have a small preview window in WebUI, start time, end time, and a playhead"."""
    _wait(pane, "document.getElementById('livePoster') && !document.getElementById('livePoster').hidden")
    box = pane.page.evaluate("""(() => { const card = document.getElementById('playback');
      const vis = id => { const e = document.getElementById(id); if (!e || e.hidden) return false;
        const r = e.getBoundingClientRect(); return card.contains(e) && r.width > 0 && r.height > 0; };
      const r = document.getElementById('livePoster').getBoundingClientRect();
      return {poster: vis('livePoster'), start: vis('timelineStart'), position: vis('elapsed'), end: vis('duration'), playhead: vis('seek'),
              w: r.width, h: r.height}; })()""")
    assert box["poster"] and box["start"] and box["position"] and box["end"] and box["playhead"], box
    assert 100 < box["w"] <= 440, box
    assert pane.page.locator("#timelineStart").inner_text() == "0:00"
    assert pane.page.evaluate("document.getElementById('duration').textContent") == "1:30:00"
    assert float(pane.page.locator("#seek").evaluate("(e)=>parseFloat(e.style.getPropertyValue('--sc-seek-fill'))")) > 0


def test_R2_playhead_moves_live_for_local_files(pane):
    """R2 "The playhead should move live"."""
    _wait(pane, "document.getElementById('elapsed').textContent !== '0:00'")
    seen, start = [], time.monotonic()
    while time.monotonic() - start < 2.4:  # no status request is forced: client-side interpolation
        seen.append((_elapsed_s(pane), float(pane.page.evaluate("document.getElementById('seek').value"))))
        pane.page.wait_for_timeout(120)
    secs = [s for s, _ in seen]
    assert secs == sorted(secs) and secs[-1] - secs[0] >= 2, secs
    values = [v for _, v in seen]
    assert values == sorted(values) and len(set(values)) > 8, "playhead must glide, not hop once a poll"


def test_R2_playhead_moves_live_on_external_streams(pane):
    """R2 "The playhead should move live, even on external streams"."""
    _load(pane, kind="external", title="Live channel", base=30.0, t0=time.monotonic())
    _wait(pane, "document.getElementById('duration').textContent === 'Live'")
    first = _elapsed_s(pane)
    deadline = time.monotonic() + 20  # poll: a loaded host may delay the page timer
    while _elapsed_s(pane) - first < 2 and time.monotonic() < deadline:
        pane.page.wait_for_timeout(200)
    assert _elapsed_s(pane) - first >= 2, "elapsed froze on an external stream"
    assert pane.page.evaluate("document.getElementById('duration').textContent") == "Live"  # honest end time
    # not a frozen bar: determinate fill is absent, so the browser animates it
    assert pane.page.evaluate("!document.getElementById('progress').hasAttribute('value')")
    assert pane.page.evaluate("!document.getElementById('livePoster').hidden")


def test_R3_preview_window_is_not_kept_updated_while_playing(pane):
    """R3 "don't keep the preview window updated"."""
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'art'")
    pane.net.clear()
    for _ in range(4):  # several status snapshots while the film plays on
        _refresh(pane)
        pane.page.wait_for_timeout(700)
    assert _kind(pane) == "art" and _near(_pixel(pane), ART_RGB)
    assert "preview" not in pane.net and pane.net.count("cover") == 0, pane.net
    assert pane.room.frames.requests == []


def test_R4_cover_art_found_is_shown_with_smoothcast_border(pane):
    """R4 "when a movie or show loads do a lookup on the file and show cover art with a smoothcast border"."""
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'art'")
    assert _near(_pixel(pane), ART_RGB)
    assert _border(pane) >= 2
    badge = pane.page.evaluate("document.querySelector('#livePoster figcaption').textContent")
    assert "SmoothCast" in badge and "cover art" in badge.lower()
    _load(pane, title="Alien.1979.720p.mkv")  # a second load looks up again
    _wait(pane, "document.querySelector('#livePoster').dataset.kind === 'art'")
    assert pane.net.count("cover") >= 1


def test_R4_no_art_found_shows_bordered_placeholder_border_only_on_art(pane):
    """R4 "show cover art with a smoothcast border to show the user it's cover art" (border only on art)."""
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'art'")
    _load(pane, art=None, title="Obscure.Film.2001.mkv")
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'placeholder' && "
                "document.querySelector('#livePoster .lp-card') && document.querySelector('#livePoster .lp-card').offsetWidth > 0")
    assert _border(pane) >= 2
    text = pane.page.evaluate("document.querySelector('#livePoster .lp-card').textContent")
    assert "Obscure Film" in text and "2001" in text
    # a real frame (see R5) drops the border: asserted there.


def test_R5_scrub_click_shows_a_real_still_without_border(pane):
    """R5 "when the user clicks a place on the playback timeline scrubber, the preview window shows a preview still from the video"."""
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'art'")
    _click_seek(pane, 0.5)
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'frame'")
    assert _near(_pixel(pane), FRAME_RGB)
    assert _border(pane) == 0
    _settle(pane, DUR * 0.5)  # the exact still follows the fast one


def test_R5a_scrub_while_playing_seeks_keeps_playing_and_still_stays(pane):
    """R5a "If it's playing it plays from there with just the still staying"."""
    _click_seek(pane, 0.25)
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'frame'")
    burst = _settle(pane, DUR * 0.25)
    seeks = [a for a in pane.room.actions if a[0] == "seek"]
    assert len(seeks) == 1 and abs(seeks[0][1]["value"] - DUR * 0.25) < DUR * 0.06
    assert pane.room.state == "PLAYING" and not [a for a in pane.room.actions if a[0] != "seek"]
    before = _elapsed_s(pane)
    for _ in range(3):
        _refresh(pane)
        pane.page.wait_for_timeout(600)
    assert _elapsed_s(pane) > before  # it plays on from the new point
    assert _kind(pane) == "frame" and _border(pane) == 0 and _near(_pixel(pane), FRAME_RGB)
    assert pane.room.frames.requests == burst  # after settling, no refresh while it plays


def test_R5b_scrub_while_paused_stays_paused_and_shows_the_still(pane):
    """R5b "If stopped it stays stopped and just shows the still at that time point"."""
    pane.room.dispatch("play_pause", {})
    pane.room.actions.clear()
    _refresh(pane)
    _wait(pane, "document.getElementById('state').textContent.toLowerCase().includes('paus')")
    _click_seek(pane, 0.75)
    _wait(pane, "document.getElementById('livePoster').dataset.kind === 'frame'")
    assert _near(_pixel(pane), FRAME_RGB) and _border(pane) == 0
    _settle(pane, DUR * 0.75)
    acts = [a[0] for a in pane.room.actions]
    assert acts == ["seek"], acts  # no play_pause, no queue_play
    assert pane.room.state == "PAUSED"
    held = _elapsed_s(pane)
    pane.page.wait_for_timeout(1300)
    assert _elapsed_s(pane) == held  # the playhead stays put while paused
    assert _kind(pane) == "frame"


def test_idle_preview_stays_visible_and_playback_precedes_onboarding(pane):
    pane.room.state = "IDLE"
    # Real idle status must clear active as the daemon does.
    original = pane.room.dispatch
    def dispatch(action, payload):
        result = original(action, payload)
        if action == "status":
            result.update(active=False, title="", can_preview=False, preview_id=None, cover_id=None,
                          receiver="", duration=0, position=0, can_seek=False)
        return result
    pane.room.rig.server.dispatch = dispatch
    _refresh(pane)
    _wait(pane, "document.getElementById('livePoster').dataset.idle === 'true'")
    widths = []
    for width in (320, 390, 768, 1000, 1440):
        pane.page.set_viewport_size({"width": width, "height": 800})
        layout = pane.page.evaluate("""() => {
          const rect = id => document.getElementById(id).getBoundingClientRect();
          const p = rect('playback'), art = rect('livePoster'), first = rect('getStarted');
          const surface=document.querySelector('#playback .np-overview');
          const overview=surface.getBoundingClientRect();
          const description=surface.querySelector('.np-description');
          const ds=getComputedStyle(description), ps=getComputedStyle(document.getElementById('livePoster'));
          return {player:p.top, art:art.top, artBottom:art.bottom, setup:first.top,
                  width:art.width,height:art.height,overview:overview.width,
                  descriptionTop:description.getBoundingClientRect().top,
                  descriptionBorder:parseFloat(ds.borderTopWidth),descriptionBackground:ds.backgroundColor,
                  posterBorder:parseFloat(ps.borderTopWidth),surfaceBorder:parseFloat(getComputedStyle(surface).borderTopWidth),
                  columns:getComputedStyle(surface).gridTemplateColumns.split(' ').length,
                  pageWidth:document.documentElement.scrollWidth, inner:innerWidth,
                  timeline:document.querySelector('#playback .np-timeline').getBoundingClientRect().top};
        }""")
        widths.append(layout["width"])
        assert 100 < layout["width"] <= layout["overview"], layout
        # Owner supersedes idle 16:9 with a compact, full-width unified hero.
        # Active cover and scrub-frame geometry remain protected above.
        assert abs(layout["width"] - layout["overview"]) <= 2.1, layout
        assert 140 <= layout["height"] <= 200, layout  # layout-limit: wide shallow idle scene (#8488), +-30px slack
        assert layout["columns"] == 1 and layout["artBottom"] <= layout["descriptionTop"] + 1, layout
        assert layout["descriptionBorder"] == layout["posterBorder"] == 0, layout
        assert layout["descriptionBackground"] == "rgba(0, 0, 0, 0)", layout
        assert layout["surfaceBorder"] > 0, layout
        assert pane.page.locator("#title").inner_text() == "Nothing playing"
        assert pane.page.locator("#receiver").is_visible()
        assert pane.page.locator("#idleHint").is_visible()
        if layout["pageWidth"] > layout["inner"]:  # name the culprits so a CI-only overflow is actionable
            layout["overflowing"] = pane.page.evaluate("""() => [...document.querySelectorAll('body *')].filter(e => {
              if (getComputedStyle(e).position === 'fixed' || e.getBoundingClientRect().right <= innerWidth + .5) return false;
              for (let a = e.parentElement; a && a !== document.body; a = a.parentElement)
                if (getComputedStyle(a).overflowX !== 'visible') return false;
              return true;
            }).slice(0, 8).map(e => e.tagName + '#' + e.id + '.' + String(e.className).slice(0, 50) + ' right=' + Math.round(e.getBoundingClientRect().right))""")
        assert layout["pageWidth"] <= layout["inner"], layout
        assert layout["player"] < layout["setup"]
        assert layout["artBottom"] <= layout["timeline"]
    assert widths[-1] > widths[0], widths
    brand = pane.page.locator("#livePoster .lp-brand-mark")
    assert brand.is_visible()
    pane.page.emulate_media(reduced_motion="reduce")
    assert brand.evaluate("(e)=>getComputedStyle(e).animationName") == "none"
    assert pane.page.locator("#timelineStart").inner_text() == "—"


@pytest.mark.parametrize("width", [1280, 760, 390, 320])
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_live_output_strip_uses_available_width_without_overflow(pane, width, scheme):
    page = pane.page
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=scheme)
    # Apply fixture state and measure synchronously, so a status poll cannot
    # overwrite the sample between mutation and measurement.
    measure = """state => {
      document.getElementById('masterLevels').hidden=state.hidden;
      document.getElementById('levelsClip').hidden=!state.clip;
      document.getElementById('levelsText').textContent=state.text;
      const box = id => {
        const el = document.querySelector(id), r=el.getBoundingClientRect();
        return {x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,
                overflow:el.scrollWidth-el.clientWidth};
      };
      return {deck:box('.np-control-deck'), meter:box('#masterLevels'),
              audio:box('.np-audio'), volume:box('#volume'), pair:box('.np-levels-pair'),
              clip:box('#levelsClip'), text:box('#levelsText'),
              scroll:document.documentElement.scrollWidth,client:document.documentElement.clientWidth};
    }"""
    m = page.evaluate(measure, {"hidden": False, "clip": False, "text": "Metering unavailable"})
    assert abs(m["meter"]["w"] - m["deck"]["w"]) <= 1
    assert m["volume"]["h"] >= 44
    assert m["clip"]["h"] == 0
    assert m["pair"]["w"] > 0
    assert m["scroll"] <= m["client"] + 1
    m = page.evaluate(measure, {"hidden": False, "clip": True,
                                "text": "Estimated source level · Left -12 dB, right -30 dB · clipping"})
    assert m["clip"]["h"] > 0
    assert m["text"]["overflow"] <= 1
    assert m["text"]["right"] <= m["meter"]["right"] + 1
    assert m["scroll"] <= m["client"] + 1
    m = page.evaluate(measure, {"hidden": True, "clip": False, "text": "Metering unavailable"})
    assert m["meter"]["h"] == 0


def test_main_transport_reads_and_tabs_previous_play_stop_next(pane):
    """Owner: the main buttons are ordered Prev, Play, Stop, Next, to the eye and to the keyboard."""
    buttons = pane.page.locator("#playback .np-transport button")
    wanted = ["previous", "play_pause", "stop", "next"]
    for width in (1440, 1000, 390, 320):
        pane.page.set_viewport_size({"width": width, "height": 900})
        seen = buttons.evaluate_all("""all => all.map(b => { const r = b.getBoundingClientRect();
          return {action: b.dataset.action, x: r.x, y: Math.round(r.y)}; })""")
        assert [b["action"] for b in seen] == wanted, (width, seen)
        assert [b["action"] for b in sorted(seen, key=lambda b: (b["y"], b["x"]))] == wanted, (width, seen)
    buttons.evaluate_all("all => all.forEach(b => b.disabled = false)")
    buttons.first.focus()
    tabbed = []
    for _ in wanted:
        tabbed.append(pane.page.evaluate("document.activeElement.dataset.action"))
        pane.page.keyboard.press("Tab")
    assert tabbed == wanted


def test_wide_live_pane_puts_room_status_beside_the_player(pane):
    """Historical test ID. Owner, 27 December (issue 9992): no second column; the invitation
    is the last row inside Now Playing, and everything else follows underneath."""
    probe = """() => { const r = id => document.getElementById(id).getBoundingClientRect();
      const p = r('playback'), i = r('homeInviteSlot'), x = r('livePlaybackExtras'), h = r('homePanel');
      const below = ['glance', 'companionOffer', 'getStarted', 'homeFooter'].map(r).filter(b => b.width);
      return {playerWidth: p.width, paneWidth: h.width, playerBottom: p.bottom, belowTop: below.map(b => b.top),
              inviteLeft: i.left, inviteRight: i.right, inviteTop: i.top, inviteBottom: i.bottom,
              inviteHeight: i.height, playerLeft: p.left, playerRight: p.right, extrasBottom: x.bottom,
              overflow: document.documentElement.scrollWidth - innerWidth}; }"""
    for width in (1920, 1440, 1200, 820, 390):
        pane.page.set_viewport_size({"width": width, "height": 900})
        seen = pane.page.evaluate(probe)
        assert seen["overflow"] <= 0, (width, seen)
        assert abs(seen["playerWidth"] - seen["paneWidth"]) <= 2, (width, seen)
        assert seen["belowTop"] and min(seen["belowTop"]) >= seen["playerBottom"], (width, seen)
        assert seen["playerLeft"] < seen["inviteLeft"] and seen["inviteRight"] < seen["playerRight"], (width, seen)
        assert seen["extrasBottom"] <= seen["inviteTop"] < seen["inviteBottom"] <= seen["playerBottom"], (width, seen)
        assert seen["inviteHeight"] <= (90 if width >= 820 else 150), (width, seen)


def test_pressing_the_small_invite_code_enlarges_it_for_the_room(pane):
    page = pane.page
    page.route("**/join-info.json", lambda route: route.fulfill(json={"url": "http://room.local/"}))
    page.route("**/join-qr.png?*", lambda route: route.fulfill(
        content_type="image/svg+xml",
        body='<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144"><rect width="144" height="144"/></svg>'))
    page.evaluate("window.dispatchEvent(new Event('online'))")
    zoom, code = page.locator("#inviteQrZoom"), page.locator("#inviteQr")
    code.wait_for(state="visible")
    small = code.bounding_box()["width"]
    zoom.click()
    assert zoom.get_attribute("aria-expanded") == "true"
    assert code.bounding_box()["width"] >= 3 * small
    assert zoom.get_attribute("aria-label") == "Shrink the QR code"
    zoom.press("Enter")
    assert zoom.get_attribute("aria-expanded") == "false" and code.bounding_box()["width"] == small
    # A failed picture leaves nothing to enlarge.
    code.dispatch_event("error")
    assert zoom.is_disabled()

