"""SmoothCast Companion (#4241): a chosen source tab reports title and clock for tab mirroring.

HTTP cases use a private loopback portal; the journey cases load the packaged
extension into a real Chromium with local fixture pages. No receiver, no network.
"""
from __future__ import annotations

import io
import json
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_external_identify
import portal_sender_http
import sender_companion_files
from headless_external import ExternalPlayback
from test_portal import decode, login
from test_portal_live_external import ExternalRoom, sync_playwright

EXTENSION = "chrome-extension://" + "abcdefghijklmnop" * 2
MIRROR = {"display_name": "Chrome Mirroring", "app_id": "mirror", "receiver_session_id": "session-a",
          "player_state": "PLAYING", "title": "Chrome tab casting", "current_time": 5,
          "stream_type": "LIVE"}
REPORT = {"title": "Field of Dreams (1989)", "duration": 6412.0, "position": 409.0,
          "paused": False, "rate": 1}


class SenderRoom(ExternalRoom):
    """The Live test room, with the companion operations routed as the headless host does."""

    def __init__(self):
        super().__init__()
        self.cfg = {}
        self.model = self.external_sample = ExternalPlayback(
            cfg=lambda: {"external_duration_lookup": False, "external_title_duration_lookup": False})

    def dispatch(self, action, payload):
        if action in portal_sender_http.OPERATIONS.values():
            return portal_sender_http.apply(self.model, action, payload)
        if action in portal_external_identify.OPERATIONS:
            return portal_external_identify.apply(self.model, self.cfg, action, payload)
        return super().dispatch(action, payload)


@pytest.fixture()
def room():
    value = SenderRoom()
    yield value
    value.close()


def _csrf(room, cookie, origin=EXTENSION):
    status, raw, _ = room.rig.request("GET", "/api/sender/session", cookie=cookie, origin=origin)
    return decode(raw).get("csrf") if status == 200 else None


def _post(room, path, body, cookie, *, origin=EXTENSION, csrf=None):
    if csrf is None:  # the token every session already holds; no extra request
        csrf = room.rig.server.session_csrf((cookie or "").partition("=")[2]) or ""
    status, raw, _ = room.rig.request("POST", path, body, cookie=cookie, origin=origin, csrf=csrf)
    return status, decode(raw)


def test_companion_routes_need_a_room_session_its_csrf_token_and_an_extension_origin(room):
    rig = room.rig
    room.model.observe("Living Room TV", MIRROR, ours=False)
    _, joined, cookie = login(rig)
    assert _csrf(room, cookie) == joined["csrf"]
    status, raw, _ = rig.request("GET", "/api/sender/session", cookie=cookie, origin=EXTENSION)
    assert status == 200 and decode(raw)["sender_features"] == ["levels_v1"]
    assert _csrf(room, cookie, "https://evil.example") is None and _csrf(room, None) is None
    token = joined["csrf"]
    for kwargs in ({"cookie": None}, {"cookie": cookie, "origin": "https://evil.example"},
                   {"cookie": cookie, "origin": "chrome-extension://short"},
                   {"cookie": cookie, "csrf": ""}, {"cookie": cookie, "csrf": "wrong"},
                   {"cookie": "sc_portal_session=forged"}):
        status, data = _post(room, "/api/sender/bind", {}, kwargs.pop("cookie"),
                             **{"csrf": token, **kwargs})
        assert (status, data["code"]) == (401, "portal.sender_session_required"), kwargs
    assert room.model.snapshot()["title"] == "Title unavailable"
    # The room page's own mutations are not widened to extension origins.
    status, _, _ = rig.request("POST", "/api/action", {"action": "stop"}, cookie=cookie, origin=EXTENSION)
    assert status == 403
    assert _post(room, "/api/sender/bind", {}, cookie)[0] == 200


def test_bind_report_replay_release_and_same_session_renewal(room):
    _, _, cookie = login(room.rig)
    status, data = _post(room, "/api/sender/bind", {}, cookie)
    assert (status, data["code"]) == (409, "portal.sender_no_mirror")
    room.model.observe("Living Room TV", MIRROR, ours=False)
    status, bound = _post(room, "/api/sender/bind", {}, cookie)
    assert status == 200 and bound["token"] and len(bound["session"]) == 32

    send = lambda sequence, token=bound["token"], **change: _post(  # noqa: E731
        room, "/api/sender/report", {"token": token, "sequence": sequence, **REPORT, **change}, cookie)
    assert send(1)[0] == 200
    view = room.model.snapshot()
    assert (view["title"], view["duration"], view["duration_provenance"]) == (REPORT["title"], 6412.0, "sender")
    assert view["catalogue_identity"] == ("film", "field of dreams", 1989, 0)
    assert view["can_seek"] is False and 409 <= view["position"] < 420
    assert send(1)[0] == 410 and send(2, token="x" * 43)[0] == 410  # replay, wrong token
    assert send(3, title="https://example.test/watch")[0] == 410  # addresses are never a title
    assert room.model.snapshot()["title"] == REPORT["title"]
    assert send(4, title=None, duration=None, position=None)[0] == 410
    assert send(5, title="Evening news", duration=None, position=None)[0] == 200  # genuine live
    view = room.model.snapshot()
    assert (view["title"], view["duration"], view["duration_label"]) == ("Evening news", None, "Source length unknown")

    room.rig.server.sender_limiter = None  # this case is about the lease, not the rate limit
    assert _post(room, "/api/sender/release", {"token": "y" * 43}, cookie)[0] == 200
    assert room.model.snapshot()["duration_provenance"] == "sender"  # a stranger's token releases nothing
    assert _post(room, "/api/sender/release", {"token": bound["token"]}, cookie)[0] == 200
    assert room.model.snapshot()["title"] == "Title unavailable" and send(6)[0] == 410

    status, renewed = _post(room, "/api/sender/bind", {"expect": bound["session"]}, cookie)
    assert status == 200 and renewed["token"] != bound["token"]
    room.model.observe("Living Room TV", {**MIRROR, "receiver_session_id": "session-b"}, ours=False)
    assert send(7, token=renewed["token"])[0] == 410  # a new cast revokes the old lease
    status, data = _post(room, "/api/sender/bind", {"expect": bound["session"]}, cookie)
    assert (status, data["code"]) == (409, "portal.sender_session_changed")


def test_report_rate_is_bounded_per_participant(room):
    _, _, cookie = login(room.rig)
    room.model.observe("Living Room TV", MIRROR, ours=False)
    statuses = [_post(room, "/api/sender/release", {"token": "z"}, cookie)[0] for _ in range(20)]
    assert statuses[0] == 200 and 429 in statuses


def test_guide_and_archive_are_public_and_the_extension_asks_for_the_least(room):
    status, body, headers = room.rig.request("GET", "/companion")
    page = body.decode()
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert 'href="/"' in page and 'href="/companion/smoothcast-companion.zip"' in page
    assert "<script" not in page
    status, body, headers = room.rig.request("GET", "/companion/smoothcast-companion.zip")
    assert status == 200 and headers["Content-Type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(body)) as bundle:
        names = set(bundle.namelist())
        manifest = json.loads(bundle.read("smoothcast-companion/manifest.json"))
    assert names == {"smoothcast-companion/" + name for name in sender_companion_files.files()}
    assert manifest["manifest_version"] == 3
    assert manifest["permissions"] == ["activeTab", "scripting", "storage"]
    assert "host_permissions" not in manifest and "content_scripts" not in manifest
    assert body == portal_sender_http.archive()  # deterministic


def test_live_page_offers_the_companion_only_for_opaque_mirroring():
    import portal
    assert '<meta name="smoothcast-portal" content="1">' in portal._HTML
    assert 'id="sourceTabHint" class="field-hint" hidden' in portal._HTML
    assert 'href="/companion"' in portal._HTML


def test_first_open_on_the_smoothcast_computer_asks_and_guests_are_never_asked(room, monkeypatch, tmp_path):
    import portal
    asked = portal._page(host_client=True).decode()
    assert sender_companion_files.OFFER_SCRIPT in asked
    assert sender_companion_files.OFFER_SCRIPT not in portal._page(host_client=False).decode()
    assert sender_companion_files.OFFER_SCRIPT not in portal._page(host_client=True, pin_required=True).decode()
    monkeypatch.setattr(sender_companion_files, "offer_pending", lambda root=None: False)
    assert sender_companion_files.OFFER_SCRIPT not in portal._page(host_client=True).decode()  # installer answered

    folder = sender_companion_files.write(tmp_path / "companion" / sender_companion_files.FOLDER)
    monkeypatch.setattr(sender_companion_files, "local_folder", lambda: folder)
    (folder / "popup.js").write_text("stale")
    _, body, _ = room.rig.request("GET", "/companion")  # loopback client: this computer
    assert "It is already on this computer" in body.decode() and str(folder) in body.decode()
    assert (folder / "popup.js").read_bytes() == sender_companion_files.files()["popup.js"]
    guest = portal_sender_http.page(host=False)
    assert str(folder) not in guest and "Download SmoothCast Companion" in guest


# --- real Chromium with the packaged extension ---------------------------------------------

_TONE = """<script>
function tone(seconds){const rate=4000,n=rate*seconds,b=new ArrayBuffer(44+n),v=new DataView(b);
  const s=(o,t)=>{for(let i=0;i<t.length;i++)v.setUint8(o+i,t.charCodeAt(i))};
  s(0,"RIFF");v.setUint32(4,36+n,true);s(8,"WAVEfmt ");v.setUint32(16,16,true);v.setUint16(20,1,true);
  v.setUint16(22,1,true);v.setUint32(24,rate,true);v.setUint32(28,rate,true);v.setUint16(32,1,true);
  v.setUint16(34,8,true);s(36,"data");v.setUint32(40,n,true);new Uint8Array(b,44).fill(128);
  return URL.createObjectURL(new Blob([b],{type:"audio/wav"}))}
</script>"""
PAGES = {
    "/film": "<title>Stream site</title>" + _TONE + """<audio id="m" loop></audio><script>
      const m=document.getElementById("m");m.src=tone(600);m.muted=true;m.play();
      navigator.mediaSession.metadata=new MediaMetadata({title:"Field of Dreams (1989)"});</script>""",
    "/episode": "<title>Watch Some Show S02E03 Online Free | Example Site</title>" + _TONE
                + """<audio id="m" loop></audio><audio id="other"></audio><script>
      const m=document.getElementById("m");m.src=tone(300);m.muted=true;m.play();
      const o=document.getElementById("other");o.src=tone(30);o.muted=true;</script>""",
    "/live": """<title>(3) Evening News - Live | Example</title><canvas id="c" width="16" height="16"></canvas>
      <video id="m" muted></video><script>
      const c=document.getElementById("c"),x=c.getContext("2d");setInterval(()=>{x.fillRect(0,0,Math.random()*16,16)},100);
      const m=document.getElementById("m");m.srcObject=c.captureStream(10);m.play();</script>""",
    "/blank": "<title>Recipes</title><p>No media here.</p>",
}


class _Pages(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = PAGES.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(("<!doctype html>" + body).encode() if body else b"")

    def log_message(self, *_args):
        pass


@pytest.fixture()
def journey(tmp_path):
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    extension = tmp_path / "smoothcast-companion"
    extension.mkdir()
    for name, data in sender_companion_files.files().items():
        (extension / name).write_bytes(data)
    # The browser's permission prompts cannot be answered headlessly; this test profile
    # pre-grants loopback, which stands in for the person pressing Allow.
    manifest = {**sender_companion_files.MANIFEST, "host_permissions": ["http://127.0.0.1/*"]}
    (extension / "manifest.json").write_text(json.dumps(manifest))
    room = SenderRoom()
    sites = ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
    threading.Thread(target=sites.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(
                str(tmp_path / "profile"), headless=True, channel="chromium",
                args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}",
                      "--autoplay-policy=no-user-gesture-required", "--disable-background-networking"])
        except Exception as exc:  # noqa: BLE001
            room.close()
            sites.shutdown()
            pytest.skip(f"Chromium is not installed: {exc}")
        worker = context.service_workers[0] if context.service_workers else context.wait_for_event("serviceworker")
        errors = []
        live = context.pages[0]
        live.on("pageerror", lambda e: errors.append(str(e)))
        origin = f"http://{room.rig.host}"
        live.goto(origin + "/", wait_until="domcontentloaded")
        live.locator("#name").fill("Ext")
        live.locator("#loginForm button").click()
        live.locator("#dashboard").wait_for()

        def popup(page):
            """The toolbar popup for ``page``, opened as a tab so the test can drive it."""
            tabs = worker.evaluate("chrome.tabs.query({})")
            tab = next(t["id"] for t in tabs if t["url"] == page.url)
            view = context.new_page()
            view.on("pageerror", lambda e: errors.append(str(e)))
            view.goto(worker.url.replace("worker.js", f"popup.html?tab={tab}"))
            return view

        def source(path):
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{sites.server_address[1]}{path}")
            return page

        yield SimpleNamespace(room=room, live=live, popup=popup, source=source, worker=worker, origin=origin)
        context.close()
    sites.shutdown()
    sites.server_close()
    room.close()
    assert not errors, errors


def _live_shows(journey, **expected):
    """Refresh the Live page until these element ids show exactly this text."""
    journey.live.wait_for_function(
        "expected => { refresh(); return Object.entries(expected).every("
        "([id, text]) => document.getElementById(id).textContent === text); }",
        arg=expected, timeout=8000, polling=150)


def _link(journey):
    from playwright.sync_api import expect
    view = journey.popup(journey.live)
    view.locator("#link").click()
    expect(view.locator("#message")).to_contain_text("SmoothCast is linked")
    expect(view.locator("#hostName")).to_have_text("Linked to " + journey.origin)
    view.close()


def test_film_tab_shows_title_length_and_position_then_stops_when_the_cast_changes(journey):
    from playwright.sync_api import expect
    live, room = journey.live, journey.room
    room.model.observe("Living Room TV", MIRROR, ours=False)
    live.evaluate("refresh()")
    expect(live.locator("#title")).to_have_text("External Stream")  # web wording (#7929)
    expect(live.locator("#sourceTabText")).to_have_text("Chrome tab mirroring does not tell the TV what is playing.")
    expect(live.locator("#sourceTabLink")).to_be_visible()
    live.evaluate("window.companionJourney = document.querySelector('#playback')")

    tab = journey.source("/film")
    unlinked = journey.popup(tab)
    expect(unlinked.locator("#setup")).to_be_visible()  # nothing is read or sent before linking
    unlinked.close()
    _link(journey)
    view = journey.popup(tab)
    expect(view.locator("#title")).to_have_value("Field of Dreams (1989)")
    expect(view.locator("#detected")).to_have_text("Found: Audio · 10:00 · playing")
    expect(view.locator("#chooser")).to_be_hidden()
    view.locator("#share").click()
    expect(view.locator("#sharing")).to_be_visible()

    live.evaluate("refresh()")
    expect(live.locator("#title")).to_have_text("Field of Dreams (1989)")
    expect(live.locator("#duration")).to_have_text("10:00")
    expect(live.locator("#duration")).to_have_attribute("title", "Duration reported by the paired source tab")
    expect(live.locator("#sourceTabText")).to_have_text(
        "Title and time come from the tab you shared with SmoothCast Companion.")
    expect(live.locator("#sourceTabLink")).to_be_hidden()
    assert live.locator("#seek").is_hidden()  # a source clock never grants seeking
    assert room.model.snapshot()["catalogue_identity"] == ("film", "field of dreams", 1989, 0)

    tab.evaluate("m.pause(); m.currentTime = 123")
    _live_shows(journey, elapsed='2:03', state='External · Paused')

    # A different cast must never inherit this tab's title; the companion stops by itself.
    room.model.observe("Living Room TV", {**MIRROR, "receiver_session_id": "session-b"}, ours=False)
    tab.evaluate("m.play()")
    journey.worker.evaluate("""() => new Promise(done => { const poll = async () =>
        (await chrome.storage.session.get('share')).share ? setTimeout(poll, 100) : done(); poll(); })""")
    live.evaluate("refresh()")
    expect(live.locator("#title")).to_have_text("External Stream")  # web wording (#7929)
    again = journey.popup(tab)
    expect(again.locator("#source")).to_be_visible()
    expect(again.locator("#message")).to_contain_text("The cast changed")
    assert live.evaluate("window.companionJourney === document.querySelector('#playback')")  # no reload
    assert not room.actions  # and no receiver command


def test_episode_needs_a_choice_between_players_and_a_typed_title_wins(journey):
    from playwright.sync_api import expect
    room = journey.room
    room.model.observe("Living Room TV", MIRROR, ours=False)
    _link(journey)
    tab = journey.source("/episode")
    tab.evaluate("document.getElementById('other').play()")  # two players now compete
    view = journey.popup(tab)
    expect(view.locator("#title")).to_have_value("Some Show S02E03")  # suggestion from the tab title
    expect(view.locator("#chooser")).to_be_visible()
    expect(view.locator("#share")).to_be_disabled()  # never guess between active players
    view.locator("#player").select_option(label="Audio · 5:00 · playing")
    view.locator("#share").click()
    expect(view.locator("#sharing")).to_be_visible()
    _live_shows(journey, title='Some Show S02E03')
    assert room.model.snapshot()["catalogue_identity"] == ("episode", "some show", 2, 3)
    assert room.model.snapshot()["duration"] == 300

    view.locator("#stop").click()
    expect(view.locator("#source")).to_be_visible()
    assert room.model.snapshot()["title"] == "Title unavailable"
    view.locator("#title").fill("My sister's wedding video")
    view.locator("#player").select_option(label="Audio · 5:00 · playing")
    view.locator("#share").click()
    expect(view.locator("#sharing")).to_be_visible()
    _live_shows(journey, title="My sister's wedding video")


def test_live_stream_reports_a_title_without_inventing_a_length_and_blank_pages_send_nothing(journey):
    from playwright.sync_api import expect
    room = journey.room
    room.model.observe("Living Room TV", MIRROR, ours=False)
    _link(journey)
    empty = journey.popup(journey.source("/blank"))
    expect(empty.locator("#message")).to_contain_text("No playing video found")
    assert room.model.snapshot()["title"] == "Title unavailable"
    tab = journey.source("/live")
    view = journey.popup(tab)
    expect(view.locator("#title")).to_have_value("Evening News")
    expect(view.locator("#detected")).to_have_text("Found: Video · live or unknown length · playing")
    view.locator("#share").click()
    expect(view.locator("#sharing")).to_be_visible()
    _live_shows(journey, title='Evening News')
    snapshot = room.model.snapshot()
    assert snapshot["duration"] is None and snapshot["position"] is None
    assert snapshot["duration_label"] == "Source length unknown"
    tab.close()  # closing the tab ends sharing at once
    _live_shows(journey, title='External Stream')  # web wording (#7929)


def test_first_open_offer_explains_opens_the_guide_and_stays_answered(journey):
    from playwright.sync_api import expect
    live = journey.live
    card = live.locator("#companionOffer")
    expect(card.locator("h2")).to_have_text("See the title, artwork and length of tabs you cast")
    expect(card.locator("p")).to_contain_text("never web addresses or history")
    assert live.evaluate("document.querySelector('#playback').nextElementSibling.id") == "companionOffer"
    with live.context.expect_page() as opened:
        card.get_by_role("button", name="Set up the Companion").click()
    guide = opened.value
    guide.wait_for_load_state("domcontentloaded")
    assert guide.url == journey.origin + "/companion"
    expect(guide.locator("h1")).to_have_text("SmoothCast Companion")
    expect(card).to_have_count(0)
    live.reload(wait_until="domcontentloaded")
    live.locator("#dashboard").wait_for()
    expect(live.locator("#companionOffer")).to_have_count(0)  # answered once in this browser


def test_sender_estimate_uses_authenticated_lease_and_clears_on_pause(room):
    _, _, cookie = login(room.rig)
    room.model.observe("Living Room TV", MIRROR, ours=False)
    _, bound = _post(room, "/api/sender/bind", {}, cookie)
    levels = {"l": -14, "r": -28, "peak_l": -8, "peak_r": -20}
    body = {"token": bound["token"], "sequence": 1, **REPORT, "levels": levels}
    assert _post(room, "/api/sender/report", body, cookie)[0] == 200
    assert room.model.snapshot()["levels"]["provenance"] == "sender_estimate"
    assert room.model.snapshot()["levels"]["r"] == -28
    assert _post(room, "/api/sender/report", {**body, "sequence": 2, "paused": True}, cookie)[0] == 200
    assert "levels" not in room.model.snapshot()


def test_optional_companion_source_sampling_of_synthetic_stereo(journey):
    from playwright.sync_api import expect
    room = journey.room
    room.model.observe("Living Room TV", MIRROR, ours=False)
    _link(journey)
    tab = journey.source("/film")
    # Local stereo WAV with deliberately unequal channel amplitudes.
    tab.evaluate("""() => {
      const rate=8000,n=rate*20,b=new ArrayBuffer(44+n*4),v=new DataView(b);
      const s=(o,t)=>{for(let i=0;i<t.length;i++)v.setUint8(o+i,t.charCodeAt(i));};
      s(0,"RIFF");v.setUint32(4,36+n*4,true);s(8,"WAVEfmt ");v.setUint32(16,16,true);
      v.setUint16(20,1,true);v.setUint16(22,2,true);v.setUint32(24,rate,true);
      v.setUint32(28,rate*4,true);v.setUint16(32,4,true);v.setUint16(34,16,true);
      s(36,"data");v.setUint32(40,n*4,true);
      for(let i=0;i<n;i++){const wave=Math.sin(i*2*Math.PI*400/rate);
        v.setInt16(44+i*4,Math.round(wave*16000),true);
        v.setInt16(46+i*4,Math.round(wave*4000),true);}
      m.src=URL.createObjectURL(new Blob([b],{type:"audio/wav"}));m.muted=false;m.play();
    }""")
    tab.wait_for_function("m.readyState >= 3 && !m.paused")
    view = journey.popup(tab)
    expect(view.locator("#estimateAudio")).not_to_be_checked()
    view.locator("#estimateAudio").check()
    view.locator("#share").click()
    expect(view.locator("#sharing")).to_be_visible()
    deadline = time.monotonic() + 12
    while True:
        levels = (room.model.snapshot() or {}).get("levels")
        if levels:
            break
        assert time.monotonic() < deadline, "No decoded source samples reported"
        tab.wait_for_timeout(150)
    assert levels["provenance"] == "sender_estimate"
    assert 8 < levels["l"] - levels["r"] < 16, levels
    assert tab.evaluate("!m.paused && !m.muted")
    journey.live.evaluate("refresh()")
    expect(journey.live.locator("#levelsText")).to_contain_text("Estimated source level")
    view.locator("#stop").click()
    expect(view.locator("#source")).to_be_visible()
    assert "levels" not in (room.model.snapshot() or {})
    assert tab.evaluate("!m.paused && !m.muted")


@pytest.mark.parametrize("invalid", [None, "", "a" * 31, "q" * 32, "A" * 32,
                                     "https://example.org/extension", "a" * 32 + "/?x=1", 123])
def test_companion_store_link_fails_closed(monkeypatch, invalid):
    monkeypatch.setattr(sender_companion_files, "WEB_STORE_ID", invalid)
    assert portal_sender_http.store_url(invalid) is None
    guide = portal_sender_http.page(host=False)
    assert "Chrome Web Store listing is not available yet" in guide
    assert "identify your media manually" in guide
    assert "https://chromewebstore.google.com/detail/" not in guide
    customer, developer = guide.split('<details id="companionDeveloper">', 1)
    assert "Developer mode" not in customer and "Load unpacked" not in customer
    assert "Developer and test installations only" in developer
    assert "Developer mode" in developer and "Load unpacked" in developer


def test_verified_companion_id_produces_only_the_official_install_link(monkeypatch):
    extension_id = "abcdefghijklmnop" * 2
    monkeypatch.setattr(sender_companion_files, "WEB_STORE_ID", extension_id)
    guide = portal_sender_http.page(host=False)
    url = "https://chromewebstore.google.com/detail/" + extension_id
    assert portal_sender_http.store_url(extension_id) == url
    assert f'href="{url}"' in guide
    assert "Install SmoothCast Companion" in guide
    assert "listing is not available yet" not in guide


def test_customer_guide_keeps_developer_setup_collapsed(journey):
    from playwright.sync_api import expect
    page = journey.context.new_page() if hasattr(journey, "context") else journey.live.context.new_page()
    try:
        page.goto(journey.origin + "/companion")
        expect(page.get_by_text("The Chrome Web Store listing is not available yet.", exact=False)).to_be_visible()
        developer = page.locator("#companionDeveloper")
        assert developer.get_attribute("open") is None
        expect(developer.get_by_text("Load unpacked", exact=True)).to_be_hidden()
        developer.locator("summary").click()
        expect(developer.get_by_text("Load unpacked", exact=True)).to_be_visible()
    finally:
        page.close()
