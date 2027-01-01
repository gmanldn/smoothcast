"""Live is home (#2076): preview and transport lead; EXTERNAL casts get the full card.

Contract consumed (backend restored separately): ``status["state"] == "EXTERNAL"`` and
``status["external"] = {title, app, art, position, duration, duration_label,
duration_provenance, paused, can_pause, can_seek, can_stop, volume, receiver}``; any
field may be null and the block may be absent. ``volume`` is a 0–100 percentage like
the top-level ``volume``; ``art`` is shown only when it is a same-origin path (page CSP).
"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import js_slice
import portal

HTML = portal._HTML
SCRIPT = HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _function(name: str) -> str:
    start = SCRIPT.index(f"function {name}(")
    end = SCRIPT.index("\nfunction ", start + 1)
    return SCRIPT[start:end]


def _home() -> str:
    return HTML[HTML.index('<section id="homePanel"'):HTML.index('<section id="queuePanel"')]


def test_live_card_leads_with_title_and_adjacent_preview_before_timeline():
    home = _home()
    # Cast & add leads the card (#5490); the title, preview and transport follow it.
    order = ['id="playback"', 'id="quickCastCard"', 'id="homeActions"', 'id="title"', 'id="nowApp"', 'id="receiver"',
             '<figure id="livePoster"', '<img id="nowArt"', 'class="np-timeline"', 'class="actions np-transport"',
             'class="np-audio"', 'id="npFine"', 'id="nowMore"', 'id="glance"', 'class="home-grid"']
    positions = [home.index(n) for n in order]
    assert positions == sorted(positions), list(zip(order, positions))
    transport = home[home.index('class="actions np-transport"'):home.index("</div>", home.index("np-transport"))]
    # Owner order for the main buttons: Prev, Play, Stop, Next.
    assert re.findall(r'data-action="([a-z_]+)"', transport) == ["previous", "play_pause", "stop", "next"]
    player = home[home.index('id="playback"'):home.index("</section>", home.index('id="playback"'))]
    for ident in ("quickCastCard", "homeActions", "uploadCastNow", "homeChooseScreen",
                  "homeAddToggle", "identifyExternal", "volume"):
        assert player.count(f'id="{ident}"') == 1
    assert '<section id="quickCastCard"' not in home  # no second casting card
    # Diagnostics now belong to Mesh; Live retains the guidance and route.
    more = home[home.index('id="nowMore"'):home.index("</section>", home.index('id="nowMore"'))]
    assert 'href="#meshStreamDiagnostics"' in more and "Explain playback controls" in more
    mesh = HTML[HTML.index('<section id="meshPanel"'):]
    for diag in ('id="streamHealth"', 'id="activityLog"'):
        assert diag not in home and mesh.count(diag) == 1
    assert '<details id="nowMore" class="help np-diagnostics np-more">' in home  # closed by default


def test_live_does_not_regrow_queue_management_controls():
    """Owner: Live must not duplicate the Queue pane; full lists, reordering and batch tools live there."""
    home = _home()
    for forbidden in ('id="queue"', 'id="clearQueue"', "queue-toolbar", "data-queue-id", "data-queue-action",
                      "data-queue-drag", "queue-select", 'id="queueSelectionCount"', "queue_move", "queue_remove"):
        assert forbidden not in home, forbidden
    # A one-line Up next summary that links to the Queue pane is the most Live carries.
    assert 'id="glanceQueue" href="#queuePanel"' in home
    assert 'id="clearQueue"' in HTML  # the real queue tools still exist in the Queue pane


NODE_CASES = r"""
const assert=require("node:assert/strict");
const full={state:"EXTERNAL",receiver:"Lounge TV",snapshot_age_ms:0,volume:40,
  media_details:"Subtitle: Chapter · Video: h264",media_size:"2.00 GB",external:{title:"Big Buck Bunny",app:"YouTube",
  art:"/api/external-art/1",position:62,duration:596,duration_label:"9:56",duration_provenance:"receiver",paused:false,
  can_pause:true,can_seek:true,can_stop:true,volume:35,receiver:"Living Room TV",details:"Fallback details"}};
let v=liveView(full);
assert.equal(v.external_view,true);assert.equal(v.active,true);assert.equal(v.state,"PLAYING");
assert.equal(v.title,"Big Buck Bunny");assert.equal(v.external_app,"YouTube");assert.equal(v.receiver,"Living Room TV");
assert.equal(v.media_details,"Subtitle: Chapter · Video: h264");assert.equal(v.media_size,"2.00 GB");
assert.equal(v.position,62);assert.equal(v.duration,596);assert.equal(v.length_label,"9:56");assert.equal(v.volume,35);
assert.equal(v.can_play_pause,true);assert.equal(v.can_seek,true);assert.equal(v.can_stop,true);
assert.equal(v.external_art,"/api/external-art/1");assert.equal(v.can_preview,false);assert.equal(v.cover_id,null);
assert.equal(v.state_label,"External · Playing");
assert.equal(projectPosition(v,0,2000),64,"the external clock advances smoothly while playing");
assert.equal(shortcutCommand("next",v,0,0),null,"never skip SmoothCast's queue over another app");
assert.equal(shortcutCommand("previous",v,0,0),null);
assert.deepEqual(shortcutCommand("play_pause",v,0,0),{action:"play_pause"});
v=liveView({...full,external:{...full.external,paused:true}});
assert.equal(v.state,"PAUSED");assert.equal(v.state_label,"External · Paused");
assert.equal(projectPosition(v,0,5000),62,"a paused external clock holds");
v=liveView({...full,external:{...full.external,can_pause:false,can_seek:false,can_stop:false,volume:null,art:"http://tv.local/a.jpg"}});
assert.equal(v.can_play_pause,false);assert.equal(v.can_seek,false);assert.equal(v.can_stop,false);assert.equal(v.volume,null);
assert.equal(v.external_art,"","remote artwork is not loaded (page CSP is same-origin)");
assert.equal(shortcutCommand("play_pause",v,0,0),null);
v=liveView({state:"EXTERNAL",external:{title:"Example",details:"Receiver details"},media_size:"Size unavailable"});
assert.equal(v.media_details,"Receiver details","external details fill a missing top-level field");
assert.equal(v.media_size,"");
const nulls={};for(const k of Object.keys(full.external))nulls[k]=null;
v=liveView({state:"EXTERNAL",receiver:"Kitchen speaker",title:null,external:nulls});
assert.equal(v.title,"External Stream");assert.equal(v.receiver,"Kitchen speaker");
assert.equal(v.position,0);assert.equal(v.duration,0);assert.equal(v.length_label,"");assert.equal(v.state,"BUFFERING");
assert.equal(projectPosition(v,0,5000),0,"an unknown position never runs a clock");
assert.equal(v.can_seek,false);assert.equal(v.volume,null);assert.equal(v.external_app,"");
for(const val of Object.values(v))assert.ok(!(typeof val==="number"&&Number.isNaN(val)),"no NaN");
v=liveView({state:"EXTERNAL",receiver:"Lounge TV",title:"Netflix",active:false,volume:20});
assert.equal(v.title,"Netflix");assert.equal(v.state,"EXTERNAL");assert.equal(v.external_view,true);
assert.equal(v.can_play_pause,false);assert.equal(v.can_stop,false);assert.equal(v.can_seek,false);assert.equal(v.volume,20);
assert.equal(projectPosition(v,0,5000),0,"no clock without an external block");
const local={state:"PLAYING",title:"Film",active:true};assert.equal(liveView(local),local,"SmoothCast playback is untouched");
assert.equal(nowPlayingTitle("Deadpool.2016.RERIP.PROPER.1080p.mkv"),"Deadpool (2016)");
assert.equal(nowPlayingTitle("Alien.1979.720p.mkv"),"Alien (1979)");
assert.equal(nowPlayingTitle("Ordinary title"),"Ordinary title");
console.log("ok");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_external_view_maps_contract_fields_and_gates_transport_in_node():
    script = "\n".join(_function(n) for n in ("liveView", "projectPosition", "shortcutCommand", "nowPlayingTitle")) + NODE_CASES
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


def test_transport_is_optimistic_and_external_gates_reach_every_entry_point():
    status = js_slice.functions(SCRIPT, "applyStatus")
    assert "const s=liveView(raw);" in status and "renderExternalCast(s);" in status
    assert "s.external_view?false:undefined" in status  # Previous/Next stay disabled for another app
    assert "renderSharedQueue(raw)" in status
    assert "renderRoomTransfers(s)" in status  # the same normalised playback identity
    assert "renderRoomTransfers(raw)" not in status
    assert 'if(!busy&&(action==="play_pause"||action==="stop"))optimisticTransport(action);' in SCRIPT


# --- real headless browser -------------------------------------------------------------

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None


class ExternalRoom:
    def __init__(self):
        from test_portal import PortalRig
        self.rig = PortalRig()
        self.rig.server.pin_required = False
        self.actions, self.paused, self.base, self.t0 = [], False, 62.0, time.monotonic()
        self.external = True
        self.external_sample = None
        self.artwork = None
        self.rig.server.dispatch = self.dispatch

    def position(self):
        return self.base if self.paused else self.base + time.monotonic() - self.t0

    def dispatch(self, action, payload):
        if action == "status":
            status = {"state": "EXTERNAL", "state_label": "External playback", "receiver": "Living Room TV",
                      "title": "", "active": False, "queue": [], "volume": 35,
                      "media_details": "Subtitle: Sample chapter", "media_size": "1.20 GB"}
            if self.external_sample is not None:
                status["external"] = self.external_sample.snapshot()
            elif self.external:
                status["external"] = {
                    "title": "Big Buck Bunny", "app": "YouTube", "art": self.artwork, "position": self.position(),
                    "duration": 596.0, "duration_label": "9:56", "duration_provenance": "receiver",
                    "paused": self.paused, "can_pause": True, "can_seek": True, "can_stop": False,
                    "volume": 35, "receiver": "Living Room TV"}
            return status
        if action in {"play_pause", "seek", "stop", "next", "previous"}:
            self.actions.append(action)
        if action == "play_pause":
            self.base, self.t0, self.paused = self.position(), time.monotonic(), not self.paused
        return "accepted"

    def close(self):
        self.rig.server.shutdown()
        self.rig.server.server_close()


@pytest.fixture()
def external_page():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    room = ExternalRoom()
    origin = f"http://{room.rig.host}"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        except Exception as exc:  # noqa: BLE001
            room.close()
            pytest.skip(f"Chromium is not installed: {exc}")
        page = browser.new_context(viewport={"width": 320, "height": 800}, service_workers="block").new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
        page.goto(origin + "/", wait_until="domcontentloaded")
        page.locator("#name").fill("Ext")
        page.locator("#loginForm button").click()
        page.locator("#dashboard").wait_for()
        yield SimpleNamespace(room=room, page=page)
        browser.close()
    room.close()
    assert not errors, errors


def _seconds(text: str) -> int:
    total = 0
    for part in text.split(":"):
        total = total * 60 + int(part)
    return total


def test_external_cast_shows_title_app_clock_and_permitted_transport(external_page):
    page, room = external_page.page, external_page.room
    page.wait_for_function("() => document.getElementById('title').textContent === 'Big Buck Bunny'")
    card = page.evaluate("""() => { const t = id => document.getElementById(id).textContent.trim();
      const btn = a => document.querySelector('#playback [data-action="' + a + '"]');
      return {app: t('nowApp'), appShown: !document.getElementById('nowApp').hidden, state: t('state'),
        receiver: t('receiver'), duration: t('duration'), seek: !document.getElementById('seek').hidden
          && !document.getElementById('seek').disabled,
        details: t('nowDetails'), detailsShown: !document.getElementById('nowDetails').hidden,
        play: !btn('play_pause').disabled, stop: !btn('stop').disabled, next: !btn('next').disabled,
        previous: !btn('previous').disabled, volume: t('volumeText'),
        poster: !document.getElementById('livePoster').hidden,
        sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth}; }""")
    assert card["appShown"] and card["app"] == "From YouTube", card
    assert card["state"] == "External · Playing" and "Living Room TV" in card["receiver"], card
    assert card["duration"] == "9:56" and card["seek"], card
    assert card["detailsShown"] and "Subtitle: Sample chapter" in card["details"] and "1.20 GB" in card["details"], card
    assert card["play"] and not card["stop"] and not card["next"] and not card["previous"], card
    assert card["volume"] == "35%" and card["poster"] and card["sideways"] == 0, card
    assert page.locator("#livePoster .lp-card strong").text_content() == "Big Buck Bunny"
    assert page.locator("#livePoster .lp-card span").text_content() == "External media"
    assert page.locator("#livePoster figcaption").is_hidden()
    first = _seconds(page.evaluate("document.getElementById('elapsed').textContent"))
    page.wait_for_function(
        "([first]) => { const t = document.getElementById('elapsed').textContent.split(':').map(Number);"
        " return t.reduce((a, b) => a * 60 + b, 0) >= first + 2; }", arg=[first], timeout=20000)

    page.locator('#playback [data-action="play_pause"]').click()
    page.wait_for_function("() => document.getElementById('state').textContent.includes('Paused')")
    assert room.actions == ["play_pause"] and room.paused
    held = page.evaluate("document.getElementById('elapsed').textContent")
    page.wait_for_timeout(1300)
    assert page.evaluate("document.getElementById('elapsed').textContent") == held, "paused clock moved"


def _live_stack_geometry(page) -> str:
    """Every visible block above the transport with its height and wrapped line count, so a
    layout overrun names the element that grew under that machine's fonts (#6361)."""
    details = page.evaluate("""() => {
        const stop = document.querySelector('#playback [data-action="play_pause"]');
        const limit = stop ? stop.getBoundingClientRect().top : Infinity;
        const rows = [...document.querySelectorAll('#homePanel *, #playback *')].filter(el => {
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            return r.height > 0 && r.bottom <= limit + 1 && cs.display !== 'inline';
        }).map(el => {
            const r = el.getBoundingClientRect();
            const lh = parseFloat(getComputedStyle(el).lineHeight) || 0;
            return [el.id || el.tagName.toLowerCase() + '.' + String(el.className).split(' ')[0],
                    Math.round(r.top), Math.round(r.height), lh ? Math.round(r.height / lh) : 0,
                    getComputedStyle(el).fontFamily.slice(0, 40)];
        }).slice(0, 40);
        const labels = [...document.querySelectorAll('#playback .np-time-labels small')].map(el => {
            const range = document.createRange();
            range.selectNodeContents(el);
            return {text: el.textContent.trim(), lines: range.getClientRects().length};
        });
        const padding = getComputedStyle(document.querySelector('#playback'));
        return {
            rows,
            labels,
            padding: [padding.paddingTop, padding.paddingRight, padding.paddingBottom, padding.paddingLeft],
        };
    }""")
    return (
        f"\nTimeline labels (text, rendered lines): {details['labels']!r}"
        f"\nEffective playback padding (top, right, bottom, left): {details['padding']!r}"
        "\n" + "\n".join(" ".join(map(str, row)) for row in details["rows"])
    )


# The first screen the product promises: primary actions stay inside this viewport height.
VIEWPORT_HEIGHT = 850


def test_live_keeps_primary_actions_visible_and_discloses_fine_controls(external_page):
    page = external_page.page
    for width in (320, 390, 1280):
        page.set_viewport_size({"width": width, "height": VIEWPORT_HEIGHT})
        assert page.locator("#title").is_visible()
        # #10158: with no local file open the local/TV view switch is a dead control and takes a row.
        assert page.locator("#openLocalViewSwitch").count() == 1
        assert not page.locator("#openLocalViewSwitch").is_visible(), f"{width}px: idle view switch shown"
        preview = page.locator('#livePoster[data-external="true"]').bounding_box()
        title = page.locator("#title").bounding_box()
        card = page.locator("#playback").bounding_box()
        transport = page.locator('#playback [data-action="play_pause"]').bounding_box()
        assert preview and 100 < preview["width"] <= 400, preview
        assert abs(preview["height"] - preview["width"] * 9 / 16) <= 2, preview
        assert min(card["width"] - 40, 240) <= preview["width"], (preview, card)
        assert preview["y"] + preview["height"] <= title["y"] + 1, (preview, title)
        assert abs((preview["x"] + preview["width"] / 2) - (card["x"] + card["width"] / 2)) <= 2
        if width <= 390:
            labels = page.locator("#playback .np-time-labels small").evaluate_all("""elements => elements.map(el => {
                const range = document.createRange();
                range.selectNodeContents(el);
                return {text: el.textContent.trim(), lines: range.getClientRects().length};
            })""")
            assert all(label["lines"] == 1 for label in labels), (
                f"{width}px viewport: timeline labels must fit on one line; labels={labels!r}"
                f"{_live_stack_geometry(page)}")
        bottom = transport["y"] + transport["height"] if transport else None
        assert bottom is not None and bottom <= VIEWPORT_HEIGHT, (
            f"{width}px viewport: primary Play bottom={bottom!r}px exceeds the {VIEWPORT_HEIGHT}px viewport; "
            f"transport={transport!r}{_live_stack_geometry(page)}")
        assert page.locator('#playback [data-action="play_pause"]').is_visible()
        assert page.locator("#volume").is_visible()
        assert page.locator("#uploadCastNow").is_visible()
        assert page.locator("#toggleMute").is_visible()  # no disclosure to open (#9539)
        assert page.evaluate("() => document.documentElement.scrollWidth === innerWidth")


def test_external_film_shows_estimated_end_and_moving_read_only_playhead(external_page):
    from headless_external import ExternalPlayback

    page, room = external_page.page, external_page.room
    room.external_sample = ExternalPlayback()
    room.external_sample.observe("Living Room TV", {
        "player_state": "PLAYING", "current_time": 47 * 60 + 17,
        "title": "The.Man.Who.Skied.Down.Everest.1975.1080p.BluRay.x264.AAC-[YTS.MX].mp4",
        "display_name": "Default Media Receiver",
    }, ours=False)
    page.evaluate("refresh()")
    page.wait_for_function("() => document.getElementById('duration').textContent === '1:26:00 (estimated)'")
    # Compact Live identity separates the year without losing it or presenting
    # a catalogue estimate as an exact receiver-reported runtime.
    assert page.locator("#title").is_visible()
    assert page.locator("#title").text_content() == "The Man Who Skied Down Everest"
    assert page.locator("#nowSummary").is_visible()
    assert page.locator("#nowSummary").text_content() == "1975 · 1h 26m (estimated)"
    assert page.locator("#glanceTitle").text_content() == "The Man Who Skied Down Everest (1975)"
    assert page.locator("#seek").is_hidden()
    assert page.locator("#progress").get_attribute("max") == "5160"
    first = _seconds(page.locator("#elapsed").text_content())
    page.wait_for_function(
        "([first]) => { const t = document.getElementById('elapsed').textContent.split(':').map(Number);"
        " return t.reduce((a, b) => a * 60 + b, 0) >= first + 2; }", arg=[first], timeout=20000)
    assert room.actions == []  # observing an external film never controls its receiver


@pytest.mark.parametrize("can_start", [True, False], ids=["host", "guest"])
def test_external_cast_survives_silent_version_change_in_same_document(external_page, can_start):
    from headless_external import ExternalPlayback

    page, room = external_page.page, external_page.room
    room.external_sample = ExternalPlayback()
    room.external_sample.observe("Living Room TV", {
        "player_state": "PLAYING", "current_time": 61 * 60 + 39,
        "title": "The.Man.Who.Skied.Down.Everest.1975.1080p.BluRay.mp4",
        "display_name": "Default Media Receiver",
    }, ours=False)
    page.evaluate("refresh()")
    page.wait_for_function("() => document.getElementById('duration').textContent === '1:26:00 (estimated)'")
    page.evaluate("""() => {
      location.hash = '#homePanel';
      window.updateJourneyDocument = document.querySelector('#playback');
    }""")
    original = page.locator("#updateBtn").get_attribute("data-build")
    build = page.evaluate("() => ({build: PAGE_BUILD, client_schema: CLIENT_SCHEMA})")
    navigation, writes, reads = [], [], []
    page.on("framenavigated", lambda frame: navigation.append(frame.url))
    live = {"state": "deferred", "casting": True, "auto_restart": True, "needs_restart": True,
            "target_version": "v2.6.901", "home": {"headline": "Update prepared"}}

    def feed(route):
        if route.request.method != "GET":
            writes.append(route.request.method)
        reads.append(live["state"])
        route.fulfill(json={"ok": True, "can_start": can_start, **build, **live})

    def next_poll():
        page.evaluate("""() => {
          const realNow = Date.now;
          try {
            Date.now = () => realNow() + 60000 * (window.updateJourneyPoll = (window.updateJourneyPoll || 0) + 1);
            window.updateTick();
          } finally { Date.now = realNow; }
        }""")

    page.route("**/api/update", feed)
    next_poll()
    page.wait_for_function("() => document.getElementById('updateBtn').dataset.updateState === 'deferred'")
    assert page.locator("#updateBtn").get_attribute("data-build") == original
    assert page.locator("#updateBtn").is_visible()
    button = page.locator("#updateBtn")
    assert button.is_enabled() is can_start
    assert button.get_attribute("data-update-action") == ("check" if can_start else None)
    assert button.get_attribute("data-update-ready") == "queued"
    assert button.text_content() == "Update ready"
    # A queued host action may check only; neither role may autonomously POST.
    assert not (writes or navigation or room.actions)
    assert "v2.6.901" in page.locator("#updateBtn").get_attribute("title")
    assert page.locator("#updateStatus").is_hidden()

    live.update(state="current", home={"headline": "SmoothCast is up to date"},
                display_identity={"version": "2.6.901", "revision": "a" * 40,
                                  "label": "v2.6.901", "applied": True})
    first = _seconds(page.locator("#elapsed").text_content())
    next_poll()
    page.wait_for_function("() => document.getElementById('updateBtn').dataset.build === 'v2.6.901'")
    page.wait_for_function(
        "([first]) => { const t = document.getElementById('elapsed').textContent.split(':').map(Number);"
        " return t.reduce((a, b) => a * 60 + b, 0) >= first + 2; }", arg=[first], timeout=20000)
    assert page.evaluate("() => window.updateJourneyDocument === document.querySelector('#playback')")
    assert page.url.endswith("#homePanel")
    assert page.locator("#playback").is_visible() and page.locator("#scBoot").is_hidden()
    assert page.locator("#updateStatus").is_hidden()
    assert reads == ["deferred", "current"] and not (navigation or writes or room.actions)


def test_live_source_switch_never_reuses_the_previous_end_time(external_page):
    from headless_external import ExternalPlayback

    page, room = external_page.page, external_page.room
    room.external_sample = ExternalPlayback()

    def play(sample, heading, length):
        room.external_sample.observe("Living Room TV", {"player_state": "PLAYING",
                                     "current_time": 27, **sample}, ours=False)
        page.evaluate("refresh()")
        from playwright.sync_api import expect
        expect(page.locator("#title")).to_have_text(heading)
        expect(page.locator("#duration")).to_have_text(length)

    play({"title": "Finite film", "content_id": "movie1", "duration": 600,
          "supported_media_commands": 3}, "Finite film", "10:00")
    assert page.locator("#seek").is_visible()

    play({"title": "Live radio", "content_id": "station", "stream_type": "LIVE",
          "supported_media_commands": 3}, "Live radio", "Live")
    assert page.locator("#seek").is_hidden()
    assert page.locator("#progress").get_attribute("value") is None

    play({"title": "Uncatalogued clip", "content_id": "movie2",
          "supported_media_commands": 3}, "Uncatalogued clip", "Length unknown")
    assert page.locator("#seek").is_hidden()
    play({"title": "Uncatalogued clip", "content_id": "movie2", "duration": 360,
          "supported_media_commands": 3}, "Uncatalogued clip", "6:00")
    assert page.locator("#seek").is_visible()
    assert room.actions == []


def test_external_state_without_block_is_named_and_read_only(external_page):
    page, room = external_page.page, external_page.room
    room.external = False
    page.evaluate("refresh()")
    page.wait_for_function("() => document.getElementById('title').textContent === 'External Stream'")
    state = page.evaluate("""() => ({idle: document.getElementById('idleHint').hidden,
      app: document.getElementById('nowApp').textContent,
      disabled: [...document.querySelectorAll('#playback [data-action]')].every(b => b.disabled),
      text: document.getElementById('playback').innerText})""")
    assert state["idle"] and state["app"] == "From another app" and state["disabled"], state
    for bad in ("undefined", "null", "NaN"):
        assert bad not in state["text"], state["text"]


def test_unreachable_room_shows_compact_recovery_strip_and_retry_recovers(external_page):
    """#3932: one line plus a disclosure on the retained workspace; unsent controls never flip the card."""
    page = external_page.page
    page.wait_for_function("() => document.getElementById('title').textContent === 'Big Buck Bunny'")
    page.route("**/api/status", lambda r: r.abort())
    page.route("**/api/events*", lambda r: r.abort())
    page.evaluate("roomEvents.stop(); refresh()")
    page.wait_for_function("() => !document.getElementById('recoveryStrip').hidden")
    assert page.locator("#dashboard").is_visible()
    assert page.locator("#recoveryStrip").is_visible()
    assert page.locator("#recoveryRetry").is_visible()
    assert page.locator("#recoveryStrip").count() == 1
    assert page.evaluate("""() => {
      const strip=document.getElementById('recoveryStrip'),dashboard=document.getElementById('dashboard');
      return strip.parentNode===dashboard.parentNode && !document.getElementById('scBoot').contains(strip);
    }"""), "retained recovery must not live inside the hidden startup splash"
    strip = page.evaluate("""() => { const s = document.getElementById('recoveryStrip');
      const shown = el => !el.hidden && el.offsetParent !== null;
      return {line: document.getElementById('recoveryLine').textContent,
        small: [...s.querySelectorAll('button,a,summary')].filter(shown).map(el => [el.id || el.textContent.trim(),
          Math.round(el.getBoundingClientRect().width), Math.round(el.getBoundingClientRect().height)])
          .filter(([, w, h]) => w < 44 || h < 44),
        sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth}; }""")
    assert strip["line"].startswith("Reconnecting to SmoothCast"), strip
    assert page.locator("#errorDash").inner_text().strip() == "", "outage must not publish a duplicate dashboard error"
    assert page.locator("#recoveryStrip").bounding_box()["height"] <= 104, strip
    assert page.locator("#recoveryStrip summary").is_visible()
    page.locator("#recoveryStrip summary").click()
    assert "Showing the room as it was" in page.locator("#recoveryDetail").inner_text()
    page.locator("#recoveryStrip summary").click()
    assert strip["small"] == [] and strip["sideways"] == 0, strip
    # A control refused while the room is down never flips the card (act() guards run first).
    before = page.evaluate("document.getElementById('state').textContent")
    page.evaluate("act('play_pause')")
    assert page.evaluate("document.getElementById('state').textContent") == before, "unsent control flipped the card"
    page.unroute("**/api/status")
    page.unroute("**/api/events*")
    page.locator("#recoveryRetry").click()
    page.wait_for_function("() => document.getElementById('recoveryStrip').hidden")
    page.wait_for_function("() => document.getElementById('errorDash').textContent === ''")


def test_sender_title_cached_runtime_and_clock_survive_external_source_switch(external_page, tmp_path):
    from headless_external import ExternalPlayback
    from media_knowledge import MediaKnowledge, identity_key
    from playwright.sync_api import expect

    page, room = external_page.page, external_page.room
    cache = MediaKnowledge(tmp_path / "metadata.sqlite3")
    cache.put(identity_key(query=("film", "example the film", 2020, 0)), 5400)
    cache.put(identity_key(query=("episode", "example show", 2, 3)), 1800)
    jobs = []
    model = ExternalPlayback(
        cfg=lambda: {"external_duration_lookup": False, "external_title_duration_lookup": False},
        submit=lambda work, done: jobs.append((work, done)) or True)
    model.duration_cache = MediaKnowledge(cache.path)
    room.external_sample = model
    page.evaluate("window.externalRegressionDocument = document.querySelector('#playback')")
    def drain():
        while jobs:
            work, done = jobs.pop(0)
            work()
            done()

    base = {"player_state": "PLAYING", "current_time": 14.0, "stream_type": "BUFFERED",
            "display_name": "Default Media Receiver", "title": "Default Media Receiver"}
    film = {**base, "status_text": "Now playing: Example: The Film (2020)",
            "media_session_id": 1, "content_id": "opaque-film"}
    model.observe("Living Room TV", film, ours=False)
    # Exercise the ordinary status refresh, not a browser reload or a synthetic DOM title.
    page.evaluate("refresh()")
    expect(page.locator("#title")).to_have_text("Example: The Film (2020)")
    drain()
    page.evaluate("refresh()")
    expect(page.locator("#duration")).to_have_text("1:30:00 (estimated)")
    first = _seconds(page.locator("#elapsed").text_content())
    page.wait_for_function("(first) => {const p=document.getElementById('elapsed').textContent.split(':').map(Number);return p.reduce((a,b)=>a*60+b,0)>first}", arg=first)
    assert float(page.locator("#progress").get_attribute("max")) == 5400
    assert page.locator("#seek").is_hidden()

    model.observe("Living Room TV", {**base, "media_session_id": 2, "content_id": "opaque-episode",
                  "status_text": "Casting: Example Show S02E03"}, ours=False)
    drain()
    page.evaluate("refresh()")
    expect(page.locator("#title")).to_have_text("Example Show S02E03")
    expect(page.locator("#duration")).to_have_text("30:00 (estimated)")

    model.observe("Living Room TV", {**base, "display_name": "Chrome Mirroring",
                  "title": "Chrome tab casting", "stream_type": "LIVE", "media_session_id": 3,
                  "status_text": "Casting tab: Example: The Film (2020)"}, ours=False)
    drain()
    page.evaluate("refresh()")
    expect(page.locator("#title")).to_have_text("Example: The Film (2020)")
    expect(page.locator("#duration")).to_have_text("1:30:00 (estimated)")
    assert page.locator("#seek").is_hidden()
    assert page.evaluate("window.externalRegressionDocument === document.querySelector('#playback')")
    assert not room.actions


def test_paired_sender_browser_timeline_pause_expiry_and_new_source(external_page):
    """Actual Live rendering of a previously unknown source; no real receiver or network."""
    from headless_external import ExternalPlayback
    from playwright.sync_api import expect
    from sender_metadata import REPORT_TTL

    page, room = external_page.page, external_page.room
    now = [100.0]
    model = ExternalPlayback(clock=lambda: now[0],
                             cfg=lambda: {"external_duration_lookup": False,
                                          "external_title_duration_lookup": False})
    room.external_sample = model
    mirror = {"display_name": "Chrome Mirroring", "app_id": "mirror",
              "receiver_session_id": "session-a", "player_state": "PLAYING",
              "title": "Chrome tab casting", "current_time": 5, "stream_type": "LIVE"}
    model.observe("Living Room TV", mirror, ours=False)
    page.evaluate("refresh()")
    expect(page.locator("#title")).to_have_text("External Stream")
    expect(page.locator("#duration")).to_have_text("Unknown")
    page.evaluate("window.senderJourney = document.querySelector('#playback')")
    token = model.bind_sender()
    assert token
    report = {"title": "Uncatalogued independent video", "duration": 777, "position": 123,
              "paused": False, "rate": 1}
    assert model.report_sender(token, 0, report)
    page.evaluate("refresh()")
    expect(page.locator("#title")).to_have_text(report["title"])
    expect(page.locator("#duration")).to_have_text("12:57")
    expect(page.locator("#duration")).to_have_attribute("title", "Duration reported by the paired source tab")
    assert page.locator("#progress").get_attribute("max") == "777"
    assert page.locator("#seek").is_hidden()
    first = _seconds(page.locator("#elapsed").text_content())
    page.wait_for_function("(first) => document.getElementById('elapsed').textContent.split(':').map(Number).reduce((a,b)=>a*60+b,0)>first", arg=first)

    assert model.report_sender(token, 1, {**report, "position": 130, "paused": True})
    page.evaluate("refresh()")
    expect(page.locator("#state")).to_have_text("External · Paused")
    expect(page.locator("#elapsed")).to_have_text("2:10")
    page.wait_for_timeout(1100)
    expect(page.locator("#elapsed")).to_have_text("2:10")

    now[0] += REPORT_TTL
    page.evaluate("refresh()")
    expect(page.locator("#duration")).to_have_text("Unknown")
    expect(page.locator("#title")).to_have_text("External Stream")
    assert not model.report_sender(token, 2, report)
    model.observe("Living Room TV", {"player_state": "PLAYING", "title": "Next film (2021)",
                  "display_name": "Default Media Receiver", "current_time": 4,
                  "duration": 7200, "media_session_id": 22}, ours=False)
    page.evaluate("refresh()")
    expect(page.locator("#title")).to_have_text("Next film (2021)")
    expect(page.locator("#duration")).to_have_text("2:00:00")
    assert page.evaluate("window.senderJourney === document.querySelector('#playback')")
    assert not room.actions


def test_external_acquisition_action_is_on_home_and_only_accepts_current_external_identity():
    assert "ID External Stream &amp; Download Automatically" in _home()
    assert _home().count('id="identifyExternal"') == 1
    assert _home().index('id="homeAddToggle"') < _home().index('id="identifyExternal"')
    source = _function("externalAcquireIdentity")
    checks = r"""
const assert=require("node:assert/strict");
assert.equal(externalAcquireIdentity({state:"IDLE"}),null);
assert.equal(externalAcquireIdentity({state:"PLAYING",external:{acquisition:{youtube_id:"abcdefghijk"}}}),null);
assert.deepEqual(externalAcquireIdentity({state:"EXTERNAL",external:{acquisition:{youtube_id:"abcdefghijk",query:"film (2020)"}}}),{id:"abcdefghijk",query:"film (2020)",mirror:false});
assert.deepEqual(externalAcquireIdentity({state:"EXTERNAL",external:{duration_provenance:"mirroring",acquisition:{youtube_id:"http://private",query:null}}}),{id:null,query:null,mirror:true});
"""
    subprocess.run(["node", "-"], input=source+checks, text=True, check=True, timeout=10)


def test_exact_external_mesh_match_requires_complete_unique_online_edition():
    source = _function("exactExternalMeshMatch")
    checks = r"""
const assert=require("node:assert/strict");
const film={id:"f1990",title:"Cyrano de Bergerac",year:1990,copies:[{online:true}]};
const old={...film,id:"f1950",year:1950};
const episode={id:"ep",show:"Curb Your Enthusiasm",season:2,episode:3,copies:[{online:true}]};
const response=(items,type="films")=>({partial:false,next:null,pending_origins:[],groups:[{type,items}]});
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([film,old])),"f1990");
assert.equal(exactExternalMeshMatch("cyrano de bergerac",response([film])),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([old])),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([film,{...film,id:"other"}])),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([film,{...film,id:"offline-edition",copies:[{online:false}]}])),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([{...film,copies:[{online:false}]}])),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",{...response([film]),partial:true}),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",{...response([film]),next:"cursor"}),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",{...response([film]),pending_origins:["node"]}),null);
assert.equal(exactExternalMeshMatch("curb your enthusiasm S02E03",response([episode],"episodes")),"ep");
assert.equal(exactExternalMeshMatch("curb your enthusiasm S02E04",response([episode],"episodes")),null);
assert.equal(exactExternalMeshMatch("curb your enthusiasm S02E03",response([{...episode,episode:undefined}],"episodes")),null);
assert.equal(exactExternalMeshMatch("curb your enthusiasm S02E03",response([episode],"films")),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([{...film,copies:[{online:false}]},{...film,title:"Wrong title"}])),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([film,{...film,year:1950}])),null);
assert.equal(exactExternalMeshMatch("cyrano de bergerac (1990)",response([{...film,copies:[{online:false}]},film])),"f1990");
assert.equal(exactExternalMeshMatch("curb your enthusiasm S02E03",response([episode,{...episode,episode:4}],"episodes")),null);

"""
    subprocess.run(["node", "-"], input=source+checks, text=True, check=True, timeout=10)


@pytest.mark.parametrize("local_hit,youtube_hit", [(True, True), (False, False), (True, False)])
def test_explicit_find_retains_all_three_source_stages(external_page, local_hit, youtube_hit):
    import json
    from playwright.sync_api import expect

    page = external_page.page
    requests = []
    submissions = []
    groups = [{"type": "films", "items": [{"id": "local-film", "title": "Sintel",
               "year": 2010, "copies": [{"online": True}]}]}] if local_hit else []

    def local(route):
        requests.append("local")
        result = {"groups": groups, "partial": False, "next": None, "pending_origins": []}
        route.fulfill(status=200, content_type="text/event-stream",
                      body=f"event: results\ndata: {json.dumps(result)}\n\nevent: done\ndata: {{}}\n\n")

    def youtube(route):
        requests.append("youtube")
        route.fulfill(json={"results": [{"id": "abcdefghijk", "title": "Sintel trailer"}]
                           if youtube_hit else []})

    def magnets(route):
        requests.append("magnets")
        final = json.dumps({"results": [{"id": "a" * 40, "title": "Sintel open film",
                                         "kind": "film", "source": "WebTorrent · Blender Foundation"}]})
        route.fulfill(content_type="text/event-stream",  # progressive search (#8679)
                      body=f"event: final\ndata: {final}\n\nevent: done\ndata: {{}}\n\n")

    page.route("**/api/search/stream?*", local)
    page.route("**/api/search/youtube", youtube)
    page.route("**/api/search/magnets/stream", magnets)
    def submit(route):
        submissions.append(route.request.post_data_json)
        route.fulfill(status=202, json={"ok": True, "message": "Download accepted"})

    page.route("**/api/link-jobs", submit)
    # The controlled worker advertises search and download independently.
    page.evaluate("""() => {
      const original = renderLinkJobs;
      renderLinkJobs = state => original({...state, link_search_available:true,
        magnet_search_available:true,link_capabilities:{youtube:true,magnet:true}});
      renderLinkJobs({});
      location.hash = "#findPanel";
      localStorage.setItem("sc_magnet_fallback","0"); // legacy preference no longer disables SmartFind
    }""")
    page.locator("#findInput").fill("Sintel")
    page.wait_for_function("() => !document.getElementById('findStatus').textContent.includes('Searching') && !!document.getElementById('findStatus').textContent")
    assert "youtube" not in requests and "magnets" not in requests
    requests.clear()
    page.locator("#findSubmit").click()
    expect(page.locator("#magnetResults")).to_contain_text("Sintel open film", timeout=15000)
    assert sorted(requests) == ["local", "magnets", "youtube"]  # concurrent fan-out (#7981)
    if local_hit:
        expect(page.locator("#findResults")).to_contain_text("Sintel")
    if youtube_hit:
        expect(page.locator("#youtubeResults")).to_contain_text("Sintel trailer")
        page.locator("#youtubeResults").get_by_role("button", name="Add Sintel trailer to Up Next").click()
        expect(page.locator("#youtubeSearchStatus")).to_contain_text("Download accepted")
    assert page.locator("#magnetAuthorised").count() == 0
    assert page.locator("#youtubeAuthorised").count() == 0
    page.locator("#magnetResults").get_by_role("button", name="Add to queue").click()
    expect(page.locator("#magnetSearchStatus")).to_contain_text("Download accepted")
    expected = ["https://www.youtube.com/watch?v=abcdefghijk"] if youtube_hit else []
    assert [body["url"] for body in submissions] == [*expected, "magnet:?xt=urn:btih:" + "a" * 40]
    assert all(body["request_id"] and "authorised" not in body for body in submissions)


def test_idle_preview_and_boot_splash_share_cinematic_brand_without_masking_media(external_page):
    from playwright.sync_api import expect
    page = external_page.page
    expect(page.locator("#scBoot > .sc-cityscape")).to_have_count(1)
    # The dashboard is ready before the non-interactive 150ms splash fade ends.
    # Check both readiness and removal; never mistake a fade for a stuck boot.
    assert page.evaluate("() => window.scBootPending() === false")
    expect(page.locator("#scBoot")).to_be_hidden(timeout=1000)
    page.evaluate("window.scLivePoster.update({active:false,title:''},null,{})")
    poster = page.locator("#livePoster")
    expect(poster).to_have_attribute("data-idle", "true")
    expect(poster.locator(".lp-card strong")).to_have_text("SmoothCast")
    expect(poster.locator(".lp-card span")).to_have_text("Ready to play")
    expect(poster.locator(".sc-cityscape")).to_be_visible()
    expect(poster.locator(".lp-brand-mark")).to_be_visible()
    page.evaluate("window.scLivePoster.update({active:true,title:'Actual film',session_id:'brand-regression'},null,{})")
    expect(poster).to_have_attribute("data-idle", "false")
    expect(poster.locator(".sc-cityscape")).to_be_visible()
    expect(poster.locator(".lp-brand-mark")).to_be_visible()
    expect(poster.locator(".lp-card strong")).to_have_text("Actual film")
    expect(poster.locator("figcaption")).to_be_hidden()
    expect(poster).to_have_attribute("aria-label", "SmoothCast title card for Actual film")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_refined_cinematic_live_geometry_preserves_controls(external_page):
    page = external_page.page
    page.wait_for_function("() => !document.getElementById('dashboard').hidden")
    for scheme in ("dark", "light"):
        page.emulate_media(color_scheme=scheme)
        for width in (1024, 1280):
            page.set_viewport_size({"width": width, "height": 800})
            # Compare resting paint: the pointer left by the login click can sit
            # over an entry and give it the (intended) hover glow (#9634).
            page.mouse.move(0, 0)
            page.wait_for_function("""() => ['uploadCastNow','openLocalNow','homeChooseScreen','homeAddToggle',
              'identifyExternal'].every(id => !document.getElementById(id).matches(':hover')
              && document.getElementById(id).getAnimations().length === 0)""")
            geometry = page.evaluate("""() => {
              const card=document.getElementById('playback');
              const quick=document.getElementById('quickCastCard');
              const nav=document.querySelector('#dashboard nav');
              const css=el=>getComputedStyle(el);
              const ids=['uploadCastNow','openLocalNow','homeChooseScreen','homeAddToggle','identifyExternal'];
              const entries=ids.map(id=>document.getElementById(id));
              const style=el=>({radius:parseFloat(css(el).borderTopLeftRadius),
                borderWidth:css(el).borderTopWidth,borderColor:css(el).borderTopColor,
                fill:css(el).backgroundImage,color:css(el).color,
                glow:css(el).boxShadow,height:el.getBoundingClientRect().height});
              return {cardRadius:parseFloat(css(card).borderTopLeftRadius),
                entryRadius:parseFloat(css(entries[0]).getPropertyValue('--sc-radius-button')),
                entries:entries.map(style),
                quickHeight:quick.getBoundingClientRect().height,
                add:css(document.getElementById('liveLinkGo')).backgroundImage,
                navRadius:parseFloat(css(nav).borderTopLeftRadius),shadow:css(card).boxShadow,
                sideways:document.documentElement.scrollWidth-document.documentElement.clientWidth};
            }""")
            assert geometry["cardRadius"] <= 8, (scheme, width, geometry)
            # All five entry actions, identify included, share one look. Since #10652 (owner,
            # 1 January 2027) it is the quiet one: only the paste box's Add is bright.
            entries = geometry["entries"]
            assert len(entries) == 5 and geometry["entryRadius"] > 0, (scheme, width, geometry)
            assert all(e["radius"] == geometry["entryRadius"] and e["borderWidth"] == "2px"
                       and e["height"] >= 44 for e in entries), (scheme, width, geometry)
            for key in ("radius", "borderColor", "fill", "color", "glow"):
                assert len({e[key] for e in entries}) == 1, (scheme, width, key, geometry)
            assert entries[0]["fill"] == "none" and geometry["add"].startswith("linear-gradient("), (scheme, width, geometry)
            # layout-limit: 56px paste box, one row of actions and one hint line (#10652)
            assert geometry["quickHeight"] <= 145, (scheme, width, geometry)
            assert geometry["navRadius"] <= 8 and geometry["shadow"] == "none", (scheme, width, geometry)
            assert geometry["sideways"] <= 0, (scheme, width, geometry)
    assert page.locator("#identifyExternal").is_visible()
    assert page.locator("#scBoot > .sc-cityscape").count() == 1


def test_broken_external_art_preserves_title_card_and_recovers_on_new_identity(external_page):
    import io
    from PIL import Image
    from playwright.sync_api import expect

    page, room = external_page.page, external_page.room
    poster, art = page.locator("#livePoster"), page.locator("#nowArt")
    expect(poster).to_have_attribute("data-external", "true")
    seen = []
    def broken(route):
        seen.append("broken")
        route.fulfill(status=404, body="missing")
    page.route("**/artwork-broken.jpg", broken)
    room.artwork = "/artwork-broken.jpg"
    page.evaluate("refresh()")
    page.wait_for_function("() => document.getElementById('nowArt').complete && document.getElementById('nowArt').getAttribute('src') === '/artwork-broken.jpg'")
    expect(poster).to_be_visible()
    expect(art).to_be_hidden()
    expect(poster.locator(".lp-card strong")).to_have_text("Big Buck Bunny")
    expect(poster.locator(".sc-cityscape")).to_be_visible()
    for _ in range(3):
        page.evaluate("renderExternalCast({external_view:true, external_art:'/artwork-broken.jpg', title:'Big Buck Bunny'})")
    assert seen == ["broken"]
    payload = io.BytesIO()
    Image.new("RGB", (160, 90), (20, 80, 150)).save(payload, "JPEG")
    page.route("**/artwork-good.jpg", lambda route: route.fulfill(
        status=200, content_type="image/jpeg", body=payload.getvalue()))
    room.artwork = "/artwork-good.jpg"
    page.evaluate("refresh()")
    expect(art).to_be_visible()
    assert art.evaluate("e => e.complete && e.naturalWidth === 160")
    expect(poster).to_be_hidden()
    room.artwork = None
    page.evaluate("refresh()")
    expect(poster).to_be_visible()
    expect(art).to_be_hidden()
    assert not room.actions


def test_external_preview_geometry_and_navigation_brand_across_widths(external_page):
    from playwright.sync_api import expect

    page = external_page.page
    expect(page.locator("#livePoster")).to_have_attribute("data-external", "true")
    for width, width_limit in ((320, 240), (820, 360), (1600, 360)):
        page.set_viewport_size({"width": width, "height": 900})
        geometry = page.evaluate("""() => {
          const p=document.querySelector('#livePoster'), r=p.getBoundingClientRect();
          const nav=[...document.querySelectorAll('#dashboard nav a')].map(a=>{
            const s=getComputedStyle(a);
            return {weight:Number(s.fontWeight), border:parseFloat(s.borderTopWidth),
                    style:s.borderTopStyle, height:a.getBoundingClientRect().height};
          });
          const overview=p.closest(".np-overview").getBoundingClientRect();
          const title=document.querySelector("#title").getBoundingClientRect();
          return {w:r.width,h:r.height,nav,overflow:document.documentElement.scrollWidth-innerWidth,
            centerError:Math.abs((r.left+r.right-overview.left-overview.right)/2),
            leads:r.bottom<=title.top,beside:r.right<=title.left+1};
        }""")
        assert 0 < geometry["w"] <= 400, geometry
        # #4155 owner rule: centred and leading at every width, never a side column.
        assert width_limit - 2 <= geometry["w"] <= width_limit, geometry
        assert geometry["centerError"] <= 2 and geometry["leads"], geometry
        assert abs(geometry["w"] / geometry["h"] - 16 / 9) < .05, geometry
        assert geometry["overflow"] <= 0, geometry
        assert len(geometry["nav"]) >= 8
        assert all(n["weight"] >= 700 and n["border"] >= 1 and n["style"] == "solid"
                   and n["height"] >= 44 for n in geometry["nav"]), geometry
        expect(page.locator("#uploadCastNow")).to_be_visible()


@pytest.mark.parametrize("external", ("true", "false"))
def test_now_playing_poster_leads_centred_and_small_at_phone_tablet_desktop(external_page, external):
    """#4155: a small centred 16:9 preview leads Now Playing; never a thumbnail column."""
    from playwright.sync_api import expect

    page = external_page.page
    expect(page.locator("#livePoster")).to_have_attribute("data-external", "true")
    # Hold the room still, then select the external or own-cast styling.
    page.evaluate("""external => { window.refresh = async () => {};
        document.querySelector('#livePoster').dataset.external = external; }""", external)
    for width in (390, 800, 1280, 1440):  # 1440: the two-column Live layout (issue 9992)
        page.set_viewport_size({"width": width, "height": 900})
        seen = page.evaluate("""() => {
          const p=document.querySelector('#livePoster'), r=p.getBoundingClientRect();
          const o=p.closest('.np-overview').getBoundingClientRect();
          return {w:r.width, h:r.height,
            centerError:Math.abs((r.left+r.right-o.left-o.right)/2),
            leads:r.bottom<=document.querySelector('#title').getBoundingClientRect().top};
        }""")
        assert 200 <= seen["w"] <= 400, (width, seen)
        assert abs(seen["w"] / seen["h"] - 16 / 9) < .05, (width, seen)
        assert seen["centerError"] <= 2 and seen["leads"], (width, seen)
    # A short wide window keeps the lead centred and Play on screen without scrolling.
    page.set_viewport_size({"width": 1280, "height": VIEWPORT_HEIGHT})
    poster = page.locator("#livePoster").bounding_box()
    play = page.locator('#playback [data-action="play_pause"]').bounding_box()
    assert 200 <= poster["width"] <= 400, poster
    assert play["y"] + play["height"] <= VIEWPORT_HEIGHT, (poster, play)
    # #10117: a narrow layout's fitted width must not wrap the room name beside the desktop rail.
    assert page.locator("#homeHeading").bounding_box()["height"] < 40
    # #9388: queued local playback stays a separate, closed disclosure.
    expect(page.locator("details#localPreview")).to_have_count(1)
    expect(page.locator("#localPreview")).not_to_have_attribute("open", "")


def test_owner_external_film_length_appears_without_manual_refresh(external_page, tmp_path, monkeypatch):
    import catalogue_https
    from headless_external import ExternalPlayback
    from media_knowledge import MediaKnowledge
    from playwright.sync_api import expect
    from test_headless_external_metadata_continuity import (
        REGRESSION_FILENAME, REGRESSION_QUERY, REGRESSION_RUNTIME, REGRESSION_SAMPLE,
    )

    page, room = external_page.page, external_page.room
    jobs = []
    cache = MediaKnowledge(tmp_path / "owner-film.sqlite3")

    def fetch(url, cancelled, _deadline):
        assert not cancelled()
        host = catalogue_https.endpoint(url)[0]
        if host != "itunes.apple.com":
            # Metadata enrichment (#4173) also asks the other fixed catalogues; they know nothing here.
            assert host in {"api.tvmaze.com", "www.wikidata.org"}
            return [] if host == "api.tvmaze.com" else {"search": []}
        return {"results": [
            {"kind": "feature-movie", "trackName": REGRESSION_QUERY[1],
             "releaseDate": "2004-01-01", "trackTimeMillis": 90_000},
            {"kind": "feature-movie", "trackName": REGRESSION_QUERY[1],
             "releaseDate": "1956-01-01", "trackTimeMillis": REGRESSION_RUNTIME * 1000},
        ]}

    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(catalogue_https, "fetch_json", fetch)
    model = ExternalPlayback(submit=lambda work, done: jobs.append((work, done)) or True)
    model.duration_cache = cache
    room.external_sample = model
    page.evaluate("window.ownerRuntimeDocument = document.querySelector('#playback')")
    model.observe("Living Room TV", REGRESSION_SAMPLE, ours=False)
    expect(page.locator("#duration")).to_have_text("Length unknown", timeout=15000)
    assert REGRESSION_FILENAME in model.snapshot()["title"]
    while jobs:
        work, done = jobs.pop(0)
        work()
        done()
    # No refresh(), page.reload(), navigation or direct DOM update.
    expect(page.locator("#duration")).to_have_text("3:00:00 (estimated)", timeout=15000)
    assert float(page.locator("#progress").get_attribute("max")) == REGRESSION_RUNTIME
    first = _seconds(page.locator("#elapsed").text_content())
    assert first >= 4383
    page.wait_for_function(
        "(first) => document.getElementById('elapsed').textContent.split(':').map(Number).reduce((a,b)=>a*60+b,0)>first",
        arg=first)
    assert page.locator("#seek").is_hidden()
    assert page.evaluate("window.ownerRuntimeDocument === document.querySelector('#playback')")
    assert not room.actions


def test_external_preview_without_artwork_shows_the_logo_not_a_repeated_title(external_page):
    """#5498: the title is already beside the preview; the window shows the SmoothCast logo."""
    page = external_page.page
    page.wait_for_function("() => document.getElementById('livePoster').dataset.kind === 'placeholder'")
    poster = page.locator("#livePoster")
    assert poster.get_attribute("data-external") == "true" and poster.get_attribute("data-pending") == "false"
    seen = page.evaluate("""() => { const box = s => document.querySelector('#livePoster ' + s).getBoundingClientRect();
      const fig = box('.lp-card'), mark = box('.lp-brand-mark'), title = box('.lp-card strong'), note = box('.lp-card span');
      return {share: mark.width / fig.width, opacity: getComputedStyle(document.querySelector('#livePoster .lp-brand-mark')).opacity,
        centred: Math.abs((mark.left + mark.width / 2) - (fig.left + fig.width / 2)) < 2
          && Math.abs((mark.top + mark.height / 2) - (fig.top + fig.height / 2)) < 6,
        title: title.width * title.height, note: note.width * note.height}; }""")
    assert 0.2 <= seen["share"] <= 0.4 and seen["opacity"] == "1" and seen["centred"], seen
    assert seen["title"] <= 1 and seen["note"] <= 1, seen  # no second copy of the title on screen
    # Still announced, and the title text stays available to assistive technology.
    assert poster.get_attribute("aria-label") == "SmoothCast title card for Big Buck Bunny"
    assert page.locator("#livePoster .lp-card strong").text_content() == "Big Buck Bunny"
    # While a lookup runs, its note is shown under the logo.
    page.evaluate("document.getElementById('livePoster').dataset.pending = 'true'")
    note = page.locator("#livePoster .lp-card span").bounding_box()
    assert note["width"] > 20 and note["height"] > 8, note


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_external_acquisition_deadline_covers_headers_body_and_retry():
    # Execute the shipped click path, not a second implementation of the state machine.
    start = SCRIPT.index("let externalAcquire=null,")
    end = SCRIPT.index("\nfunction updateLinkControls()", start)
    source = SCRIPT[start:end]
    fixture = r"""
const assert=require("node:assert/strict");
let timer,clearCount=0,mode="headers",signal,listener;
global.setTimeout=(fn,ms)=>{assert.equal(ms,5000);timer=fn;return 1};
global.clearTimeout=id=>{assert.equal(id,1);clearCount++;timer=null};
const status={hidden:true,textContent:""};
const button={disabled:true,addEventListener:(name,fn)=>{assert.equal(name,"click");listener=fn}};
const input={value:"",dispatchEvent(){},focus(){}};
const $=id=>({identifyExternal:button,externalAcquireStatus:status,findInput:input}[id]);
let csrf="session-a",queueCommandSeq=0,queueRevision=1,posts=[];
const location={hash:"#homePanel"};
const refresh=()=>{};
const post=async(path,body)=>{posts.push({path,body});return {message:"accepted"}};
const film={id:"f1990",title:"Cyrano de Bergerac",year:1990,copies:[{online:true}]};
const result={partial:false,next:null,pending_origins:[],groups:[{type:"films",items:[film]}]};
function stalled(s){return new Promise((resolve,reject)=>{
  s.addEventListener("abort",()=>reject(new DOMException("aborted","AbortError")),{once:true});
})}
const fetch=async(url,options)=>{
  signal=options.signal;
  assert.ok(signal);assert.equal(options.credentials,"same-origin");
  if(mode==="headers")return stalled(signal);
  if(mode==="http")return {ok:false};
  return {ok:true,json:()=>mode==="body"?stalled(signal):
    mode==="malformed"?Promise.reject(new SyntaxError("invalid JSON")):Promise.resolve(result)};
};
"""
    checks = r"""
(async()=>{
  const state={state:"EXTERNAL",external:{acquisition:{query:"Cyrano de Bergerac (1990)"}}};
  syncExternalAcquire(state);
  for(const stalledMode of ["headers","body"]){
    mode=stalledMode;
    const pending=listener();
    await Promise.resolve();await Promise.resolve();
    assert.equal(button.disabled,true);
    assert.equal(externalAcquireBusy,true);
    assert.equal(typeof timer,"function");
    timer();await pending;
    assert.equal(signal.aborted,true);
    assert.match(status.textContent,/timed out/i);
    assert.equal(button.disabled,false);
    assert.equal(externalAcquireBusy,false);
    assert.equal(posts.length,0);
    assert.equal(timer,null);
  }
  mode="malformed";await listener();
  assert.equal(button.disabled,false);assert.equal(posts.length,0);assert.equal(timer,null);
  mode="http";await listener();
  assert.equal(location.hash,"#findPanel");assert.equal(posts.length,0);assert.equal(timer,null);
  mode="healthy";await listener();
  assert.equal(posts.length,1);assert.equal(posts[0].body.key,"f1990");
  assert.equal(button.disabled,false);assert.equal(timer,null);assert.equal(clearCount,5);
  // A new source during a pending lookup may never queue the old result.
  mode="headers";const stale=listener();
  syncExternalAcquire({state:"PLAYING"});timer();await stale;
  assert.equal(posts.length,1);assert.equal(button.disabled,true);
  assert.equal(status.hidden,true);assert.equal(timer,null);
  console.log("completed");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=fixture+source+checks, text=True,
                            check=True, timeout=10, capture_output=True)
    assert result.stdout.strip() == "completed", result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_link_job_timeout_reports_ambiguous_outcome_and_keeps_request_identity():
    start = SCRIPT.index("async function post(path,body,repeat=false){")
    end = SCRIPT.index('\nconst keepScreenOn=', start)
    fixture = r"""
const assert=require("node:assert/strict");
let timer=null,cleared=0,calls=[];
const stalePage=false,csrf="session-a",clientHeaders={};
global.setTimeout=(fn,ms)=>{assert.equal(ms,10000);timer=fn;return 1};
global.clearTimeout=id=>{assert.equal(id,1);cleared++;timer=null};
const fetch=async(path,options)=>{
  assert.equal(path,"/api/link-jobs");
  assert.equal(options.headers["X-CSRF-Token"],csrf);
  calls.push(JSON.parse(options.body));
  if(calls.length===1)return {ok:true,json:()=>new Promise((resolve,reject)=>{
    options.signal.addEventListener("abort",()=>reject(new DOMException("aborted","AbortError")),{once:true});
  })};
  return {ok:true,json:async()=>({message:"accepted"})};
};
"""
    checks = r"""
(async()=>{
  const body={url:"https://example.invalid/synthetic",request_id:"same-id",authorised:true};
  const pending=post("/api/link-jobs",body);
  await Promise.resolve();
  timer();
  await assert.rejects(pending,/check Queue.*may have succeeded/i);
  assert.equal(timer,null);
  assert.deepEqual(await post("/api/link-jobs",body),{message:"accepted"});
  assert.deepEqual(calls,[body,body]);
  assert.equal(timer,null);assert.equal(cleared,2);
  console.log("completed");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=fixture+SCRIPT[start:end]+checks,
                            text=True, check=True, timeout=10, capture_output=True)
    assert result.stdout.strip() == "completed", result.stderr


def test_live_external_synopsis_is_readable_and_clears_on_source_change():
    info = _home().split('<details id="nowMore"', 1)[1].split("</details>", 1)[0]
    assert '<p id="nowSynopsis" class="muted" hidden></p>' in info
    if not shutil.which("node"):
        pytest.skip("Node.js unavailable")
    checks = r"""
const assert=require("node:assert/strict");
const title={},synopsis={hidden:true,textContent:""};
const $=id=>({title,nowSynopsis:synopsis}[id]??null);
const monitorText=()=>{},nowPlayingTitle=title=>title;
const showing={active:true,external_view:true,rich_metadata:{description:"A verified <programme> synopsis."}};
renderNowIdentity(showing,"Programme");
assert.equal(synopsis.textContent,"A verified <programme> synopsis.");
assert.equal(synopsis.hidden,false);
renderNowIdentity({...showing,rich_metadata:null},"Replacement");
assert.equal(synopsis.textContent,"");
assert.equal(synopsis.hidden,true);
renderNowIdentity(showing,"Programme");
renderNowIdentity({...showing,active:false},"Nothing playing");
assert.equal(synopsis.textContent,"");
assert.equal(synopsis.hidden,true);
"""
    subprocess.run(["node", "-"], input=_function("renderNowIdentity") + checks,
                   text=True, check=True, timeout=10)


def _resting_glow(shadow: str) -> bool:
    """One soft 9px halo with no offset or spread: the glow a greyed-out button keeps (#9978)."""
    return shadow != "none" and shadow.count("px") == 4 and shadow.endswith(" 0px 0px 9px 0px")


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_external_id_paint_follows_real_status_reconciliation(external_page, scheme):
    """A server-driven availability change must update capability and paint together."""
    from playwright.sync_api import expect

    page, room = external_page.page, external_page.room
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    identify = page.locator("#identifyExternal")
    page.wait_for_function("() => document.getElementById('title').textContent === 'Big Buck Bunny'")
    page.mouse.move(0, 0)
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        seen = {}
        for available in (False, True, False, True):
            room.external = available
            page.evaluate("refresh()")
            if available:
                expect(identify).to_be_enabled()
            else:
                expect(identify).to_be_disabled()
            expect(identify).to_be_visible()
            expect(identify).to_have_attribute("data-entry-action", "true")
            paint = identify.evaluate("""el => {
                const s = getComputedStyle(el);
                return [s.backgroundImage,s.backgroundColor,s.color,s.boxShadow,s.opacity,s.borderRadius,s.borderTopStyle];
            }""")
            # Quiet since #10652 (owner, 1 January 2027): flat in both states, and off still looks off.
            assert paint[0] == "none" and paint[3] == "none", (scheme, width, available, paint)
            assert paint[4:6] == ["1", "12px"], (scheme, width, available, paint)
            assert paint[6] == ("solid" if available else "dashed"), (scheme, width, available, paint)
            assert (paint[1] == "rgba(0, 0, 0, 0)") is not available, (scheme, width, available, paint)
            seen[available] = paint
        assert seen[True][2] != seen[False][2], (scheme, width, seen)   # the label greys out too
    assert room.actions == [], "observing status must not control playback"


def test_live_button_palette_refreshes_across_two_css_only_generations(external_page, monkeypatch):
    """An unchanged pane fingerprint must not retain an obsolete stylesheet."""
    from playwright.sync_api import expect

    page, room = external_page.page, external_page.room
    page.emulate_media(color_scheme="dark", reduced_motion="reduce")
    room.external = False
    page.evaluate("refresh()")
    identify = page.locator("#identifyExternal")
    expect(identify).to_be_disabled()
    # The shared greyed-out colour; "ID Stream" has its own quiet look since #10652.
    play = page.locator('#playback [data-action="play_pause"]')
    expect(play).to_be_disabled()
    page.evaluate("location.hash = '#homePanel'")
    template = portal._page_template()
    original_build = portal.page_build()
    original_css = "--button-disabled:#285D8C;"
    assert original_css in template
    altered = template.replace(original_css, "--button-disabled:#315D90;")
    initial_panes = page.evaluate("PAGE_PANES")
    writes = []

    def update(route):
        if route.request.method != "GET":
            body = route.request.post_data_json
            # Host panels read their state over POST; anything else is a write.
            if not (body.get("action") == "store_notice"
                    or (body.get("action") == "failures" and set(body) == {"action", "since"})
                    or body in ({"action": "threads"}, {"action": "folders", "op": "state"},
                                {"action": "playback", "op": "state"})):
                writes.append(body)
        route.fulfill(json={"ok": True, "state": "current", "can_start": False,
                            "build": portal.page_build(), "client_schema": portal.CLIENT_SCHEMA,
                            "pane_builds": initial_panes})

    page.route("**/api/update", update)

    def assert_generation(build, colour):
        page.evaluate("window.dispatchEvent(new Event('online'))")
        page.wait_for_function("build => typeof PAGE_BUILD !== 'undefined' && PAGE_BUILD === build",
                               arg=build, timeout=20000)
        expect(page.locator("#dashboard")).to_be_visible(timeout=20000)
        expect(identify).to_be_visible()
        expect(identify).to_be_disabled()
        expect(page.locator("#scBoot")).to_be_hidden()
        expect(page.locator("#updateNotice")).to_be_hidden()
        assert page.url.endswith("#homePanel")
        assert page.evaluate("PAGE_PANES") == initial_panes
        assert play.evaluate("el => getComputedStyle(el).backgroundColor") == colour
        assert _resting_glow(play.evaluate("el => getComputedStyle(el).boxShadow"))

    assert play.evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(40, 93, 140)"
    try:
        with monkeypatch.context() as patch:
            patch.setattr(portal, "_HTML_BUILT", altered)
            portal.page_build.cache_clear()
            changed_build = portal.page_build()
            assert changed_build != original_build
            assert_generation(changed_build, "rgb(49, 93, 144)")
        portal.page_build.cache_clear()
        assert portal.page_build() == original_build
        assert_generation(original_build, "rgb(40, 93, 140)")
    finally:
        portal.page_build.cache_clear()
    assert not writes and not room.actions
