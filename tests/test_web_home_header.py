"""#591: every web screen has a persistent Home control and shows the host version."""
from __future__ import annotations

from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import portal_page_facts_js
import portal_screen_page
import version

PAGES = ["/", "/index.html", "/screen", "/nodes"]
# Pages opened with their own scripts off still need the state their styles read (#10333).
PAGE_FACTS = portal_page_facts_js.SCRIPT


class _Header(HTMLParser):
    """Records Home links and version badges, and whether each sits in a hidden view."""

    VOID = {"meta", "link", "input", "img", "br", "hr", "source", "path"}

    def __init__(self):
        super().__init__()
        self.stack: list[tuple[str, dict]] = []
        self.home: list[dict] = []
        self.versions: list[tuple[dict, str, bool]] = []
        self._in_version: dict | None = None
        self._text = ""

    def _hidden_ancestor(self) -> bool:
        return any("hidden" in attrs for _, attrs in self.stack)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id") == "scVersion":
            self._in_version, self._text = attrs, ""
            self._version_hidden = self._hidden_ancestor() or "hidden" in attrs
        if tag == "a" and (attrs.get("class") or "").split()[:1] in (["home-btn"], ["home-link"]):
            self.home.append({**attrs, "_hidden": self._hidden_ancestor() or "hidden" in attrs,
                              "_in": [t for t, _ in self.stack]})
        if tag not in self.VOID:
            self.stack.append((tag, attrs))

    def handle_endtag(self, tag):
        if self._in_version is not None and tag == "span":
            self.versions.append((self._in_version, self._text, self._version_hidden))
            self._in_version = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._in_version is not None:
            self._text += data


@pytest.fixture(scope="module")
def server():
    srv = portal._PortalHTTPServer(("127.0.0.1", 0), "234567", lambda *_: {})
    srv.nodes_provider = lambda: [{"name": "Study", "url": "http://192.168.1.9:80/"}]
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


# Line boxes per tagline word; anything above one is a mid-word break.
_WORD_LINES = """tag => {
    const node = tag.firstChild;
    return [...node.textContent.matchAll(/\\S+/g)].map(word => {
        const range = document.createRange();
        range.setStart(node, word.index);
        range.setEnd(node, word.index + word[0].length);
        return range.getClientRects().length;
    });
}"""


def _get(server, path: str) -> tuple[int, str]:
    port = server.server_address[1]
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path, headers={"Host": f"smoothcast.local:{port}"})
    reply = conn.getresponse()
    return reply.status, reply.read().decode("utf-8")


@pytest.mark.parametrize("path", PAGES)
def test_every_page_has_a_visible_home_control_and_the_exact_host_version(server, path):
    status, text = _get(server, path)
    assert status == 200
    assert "__SC_VERSION__" not in text and "/*TOKENS*/" not in text
    page = _Header()
    page.feed(text)

    if 'id="updateBtn"' in text:
        # The room carries version and build name in the update button, without the commit date.
        import commit_identity
        assert f'data-build="{commit_identity.without_date(version.identity_label())}"' in text
        assert not page.versions
    else:
        # Exactly one version badge, rendered by the server, never inside a hidden view.
        assert len(page.versions) == 1
        attrs, shown, hidden = page.versions[0]
        assert shown == version.identity_label()
        assert attrs["aria-label"] == f"Host version {version.identity_label()}"
        assert not hidden

    # Exactly one Home control, never inside a view that can be hidden, with a text label.
    homes = [h for h in page.home if "home" in (h.get("class") or "")]
    assert len(homes) == 1
    home = homes[0]
    assert not home["_hidden"]
    assert home["href"] in ("/", "#roomTop")
    assert "main" not in home["_in"]  # outside the scrolling content, so always reachable


def test_room_home_sits_in_the_sticky_app_bar_and_returns_focus_to_the_top():
    page = portal._page().decode("utf-8")
    bar = page[page.index('<header class="app-bar"'):page.index("</header>")]
    assert 'id="homeButton"' in bar and "<span>Home</span>" in bar
    assert 'id="updateBtn" data-build=' in bar and 'id="scVersion"' not in bar
    assert 'header.app-bar{position:sticky;top:0' in page
    assert '<p class="site-intro" id="roomTop" tabindex="-1">' in page  # focus target
    script = page[page.index("// #591"):]
    assert 'top.focus({preventScroll:true})' in script
    # Portable auto scrolling is immediate with the served page CSS.
    home = script[script.index("const goHome=event=>"):script.index('home.addEventListener("click",goHome)')]
    assert 'window.scrollTo({top:0,behavior:"auto"})' in home
    assert not re.search(r"(?<![-\w])scroll-behavior\s*:\s*smooth\b", page)
    assert 'behavior:"smooth"' not in home
    # Section nav docks under the bar instead of under the viewport top.
    assert "#dashboard nav{top:calc(var(--bar-h) + 6px)" in page


def test_home_navigation_executes_with_portable_scroll_and_focus():
    if not shutil.which("node"):
        pytest.skip("requires Node.js; mandatory browser lane also exercises navigation")
    script = portal._page().decode("utf-8")
    handler = script[
        script.index("const goHome=event=>"):script.index('home.addEventListener("click",goHome)')
    ]
    harness = r"""
const assert=require("node:assert/strict");
const calls=[];
const location={hash:"#queuePanel",pathname:"/",search:"?room=1"};
const history={replaceState(a,b,url){calls.push(["history",url]);location.hash=""}};
const window={scrollTo(options){assert.deepEqual(options,{top:0,behavior:"auto"});calls.push(["scroll"])}};
const top={focus(options){assert.deepEqual(options,{preventScroll:true});calls.push(["focus"])}};
let lastNavigatedHash=null;
function syncRoomBlade(){assert.equal(location.hash,"");calls.push(["route"])}
"""
    checks = r"""
goHome({preventDefault(){calls.push(["prevent"])}});
assert.deepEqual(calls,[["prevent"],["history","/?room=1"],["route"],["scroll"],["focus"]]);
assert.equal(lastNavigatedHash,"");
"""
    subprocess.run(["node", "-"], input=harness + handler + checks, text=True,
                   check=True, timeout=10)


def test_screen_home_returns_to_the_room_and_only_fades_during_untouched_playback():
    page = portal_screen_page.screen_page().decode("utf-8")
    body = page[page.index("<body>"):]
    first = body[:body.index('<div class="stage"')]
    assert 'id="homeLink" href="/"' in first  # before (outside) all four screen states
    assert 'id="scVersion"' in first
    wake = page[page.index("function wake()"):page.index("document.addEventListener(\"pointermove\"")]
    assert 'home.classList.remove("hide")' in wake
    assert '!video.paused&&!$("player").hidden' in wake  # never hidden on a slate or form
    assert ".home-link:focus-visible{opacity:1" in page  # keyboard always reveals it


def test_room_and_nodes_pages_set_theme_colour_and_explain_missing_javascript():
    import portal

    room = portal._page().decode("utf-8")
    nodes = portal._NODES_HTML
    for html in (room, nodes):
        assert 'name="theme-color"' in html
    assert "<noscript>" in room and "Turn it on in your browser settings" in room


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_bold_room_masthead_preserves_visible_controls_at_phone_and_desktop_widths(server, scheme):
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            context = browser.new_context(color_scheme=scheme, java_script_enabled=False,
                                          reduced_motion="reduce", service_workers="block")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            # Exercise actual served CSS/markup, isolating it from async status
            # fetches; the real control labels and visibility are set explicitly.
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                const dashboard = document.getElementById("dashboard");
                dashboard.hidden = false;
                // The home pane hides the masthead Now Playing chip (it shows the hero instead); use a pane that keeps it.
                dashboard.setAttribute("data-room-blade", "queuePanel");
                document.getElementById("updateBtn").textContent = "Update available";
                document.getElementById("barTransferCount").textContent = "2 transfers";
                document.getElementById("barTransferProgress").textContent = "12 MB/s";
                document.getElementById("barNowTitle").textContent = "A deliberately long currently playing title to exercise truncation";
            }""")
            page.evaluate(PAGE_FACTS)
            for width in (320, 360, 361, 390, 399, 400, 401, 406, 410, 411, 430, 559, 560, 561, 759, 760, 761, 959, 960, 961,
                          1024, 1025, 1099, 1100, 1440, 1920):
                page.set_viewport_size({"width": width, "height": 900})
                for state in range(8):
                    update, transfer, playing = (bool(state & bit) for bit in (1, 2, 4))
                    page.evaluate("""([update, transfer, playing]) => {
                        document.getElementById("updateBtn").hidden = !update;
                        document.getElementById("barTransfers").hidden = !transfer;
                        document.getElementById("barNow").hidden = !playing;
                        window.scPageFacts();
                    }""", [update, transfer, playing])
                    result = page.locator("#appBar").evaluate("""bar => {
                        const rect = node => {
                            const r = node.getBoundingClientRect();
                            return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,
                                    width:r.width,height:r.height};
                        };
                        const mark = bar.querySelector(".site-mark");
                        const title = bar.querySelector("h1");
                        const visible = [...bar.querySelectorAll(".site-mark,h1,#scVersion,.site-tagline,#donateButton,#homeButton,#updateBtn,#barTransfers,#barNow")]
                            .filter(n => !n.hidden && getComputedStyle(n).display !== "none");
                        const tagline = bar.querySelector(".site-tagline");
                        const text = document.createRange();
                        text.selectNodeContents(tagline);
                        return {bar:rect(bar), mark:rect(mark), title:rect(title),
                                taglineText:tagline.textContent,
                                home:rect(bar.querySelector("#homeButton")),
                                donate:rect(bar.querySelector("#donateButton")),
                                donateLabel:getComputedStyle(bar.querySelector(".donate-label")).display,
                                donateHeart:getComputedStyle(bar.querySelector(".donate-heart")).display,
                                now:rect(bar.querySelector("#barNow")),
                                taglineLines:[...text.getClientRects()].map(r=>({
                                    left:r.left,right:r.right,top:r.top,bottom:r.bottom})),
                                pageWidth:document.documentElement.scrollWidth,
                                tagline:rect(bar.querySelector(".site-tagline")),
                                taglineFont:parseFloat(getComputedStyle(bar.querySelector(".site-tagline")).fontSize),
                                emblem:rect(mark.querySelector("svg")),
                                weight:Number(getComputedStyle(title).fontWeight),
                                font:parseFloat(getComputedStyle(title).fontSize),
                                boxes:visible.map(rect),
                                visible:visible.map(n=>n.id||n.tagName),
                                sticky:parseFloat(getComputedStyle(document.querySelector("#dashboard nav")).top),
                                token:parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--bar-h")),
                                bodyWidth:document.documentElement.clientWidth};
                    }""")
                    case = (scheme, width, update, transfer, playing)
                    assert result["weight"] >= 800, case
                    assert result["taglineText"] == "Media, Automatically", case
                    assert result["taglineLines"], case
                    assert result["pageWidth"] <= result["bodyWidth"] + 1, case
                    for line in result["taglineLines"]:
                        assert line["left"] >= result["tagline"]["left"] - 1, case
                        assert line["right"] <= result["tagline"]["right"] + 1, case
                        assert line["top"] >= result["bar"]["top"] - 1, case
                        assert line["bottom"] <= result["bar"]["bottom"] + 1, case
                    assert ("barNow" in result["visible"]) == (playing and not
                            (width <= 760 and (update or transfer))), case
                    if width <= 760 and playing and not (update or transfer):
                        assert abs(result["home"]["top"] - result["mark"]["top"]) <= 8, case
                        assert result["now"]["top"] >= result["home"]["bottom"] - 1, case
                    # Independent, owner-approved geometry, not derived from CSS.
                    second_row = (width <= 960 and (update or transfer)) or (width <= 760 and playing)
                    expected_height = ((100 if width <= 560 else 112) if second_row
                                       else 76 if width <= 560 else 92)
                    assert abs(result["bar"]["height"] - expected_height) <= 1, (case, result["bar"])
                    assert result["token"] == expected_height, case
                    assert result["taglineFont"] < result["font"]
                    assert "donateButton" in result["visible"], case
                    if width <= 560:  # heart only, still a full touch target
                        assert result["donateLabel"] == "none" and result["donateHeart"] != "none", case
                        assert result["donate"]["width"] >= 44 and result["donate"]["height"] >= 44, case
                    if width <= 410:
                        # Owner, 27 Dec (issue 10075): the tagline sits under the wordmark, words whole.
                        assert result["tagline"]["top"] >= result["title"]["bottom"] - 1, (case, result["tagline"], result["title"])
                        assert result["tagline"]["left"] >= result["mark"]["right"] - 1, case
                        words = page.locator("#appBar .site-tagline").evaluate(_WORD_LINES)
                        assert words == [1, 1], (case, words)
                    else:
                        assert result["tagline"]["left"] >= result["title"]["right"] - 1, (case, result["tagline"], result["title"])
                    assert result["tagline"]["width"] > 0
                    assert result["tagline"]["top"] >= result["bar"]["top"] - 1
                    assert result["tagline"]["bottom"] <= result["bar"]["bottom"] + 1
                    # Desktop is the 92 px bar with the large mark (#9017).
                    assert result["mark"]["width"] >= (57 if width > 760 else 44)
                    assert result["emblem"]["width"] >= (42 if width > 760 else 34)
                    assert result["font"] >= (30 if width >= 1200 else 24 if width > 760 else 18)
                    assert "homeButton" in result["visible"]
                    assert ("updateBtn" in result["visible"]) == update
                    assert ("barTransfers" in result["visible"]) == transfer
                    assert result["sticky"] >= result["bar"]["height"]
                    for box in result["boxes"]:
                        assert box["width"] > 0 and box["height"] > 0
                        assert box["left"] >= -1 and box["right"] <= result["bodyWidth"] + 1
                        assert box["top"] >= result["bar"]["top"] - 1, (case, box, result["bar"])
                        assert box["bottom"] <= result["bar"]["bottom"] + 1, (case, box, result["bar"])
                    for i, box in enumerate(result["boxes"]):
                        for other in result["boxes"][i+1:]:
                            assert (box["right"] <= other["left"] + 1
                                    or other["right"] <= box["left"] + 1
                                    or box["bottom"] <= other["top"] + 1
                                    or other["bottom"] <= box["top"] + 1), (case, box, other)
            context.close()
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_full_desktop_masthead_absorbs_wider_text_without_sideways_scrolling(server):
    """#9073: CI fonts are wider than a developer's; letter-spacing stands in for them."""
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(viewport={"width": 961, "height": 900}, service_workers="block",
                                    java_script_enabled=False)
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                const dashboard = document.getElementById("dashboard");
                dashboard.hidden = false;
                dashboard.setAttribute("data-room-blade", "queuePanel");
                document.getElementById("updateBtn").textContent = "Update available";
                document.getElementById("barTransferCount").textContent = "2 transfers";
                document.getElementById("barTransferProgress").textContent = "12 MB/s";
                document.getElementById("barNowTitle").textContent = "A long currently playing title";
                for (const id of ["updateBtn", "barTransfers", "barNow"]) document.getElementById(id).hidden = false;
                const wide = document.createElement("style");
                wide.textContent = "#appBar *{letter-spacing:.05em!important}";
                document.head.append(wide);
            }""")
            page.evaluate(PAGE_FACTS)
            for width in (961, 1024):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0, width
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [390, 760, 1024, 1440])
def test_room_cast_target_dialog_is_centred_and_does_not_resize_masthead(server, scheme, width):
    from playwright.sync_api import expect, sync_playwright
    from portal_receiver_chip import SCRIPT

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(viewport={"width": width, "height": 680},
                                    color_scheme=scheme, service_workers="block",
                                    reduced_motion="reduce")
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            # Actual served markup/CSS and production chooser; only the external
            # status and receiver command transport are fake. A browser with
            # scripting disabled does not run listeners added afterwards, so keep
            # scripting on and replace the page's own chip with the faked instance.
            page.evaluate("""() => {
                document.getElementById("receiverChip")?.remove();
                document.getElementById("receiverDialog")?.remove();
                document.getElementById("receiverDefaultBanner")?.remove();
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                window.receiverCalls = [];
                window.receiverRoom = {can_manage_receivers:true};
                const lastRoom = window.receiverRoom;
                const post = async (url, body) => {window.receiverCalls.push([url, body]);};
                """ + SCRIPT + """
                window.receiverState = {receiver:"Lounge TV", receivers:[
                    {id:"current",name:"Lounge TV",selectable:true,selected:true},
                    {id:"next",name:"W".repeat(100),selectable:true},
                    {id:"unavailable",name:"Unavailable TV",selectable:false}
                ]};
                window.scSyncReceiverChip(window.receiverState);
            }""")
            bar = page.locator("#appBar")
            chip = page.locator("#receiverChip")
            dialog = page.get_by_role("dialog", name="Room cast target")
            original = bar.bounding_box()
            assert original is not None
            if width > 760:
                assert abs(original["height"] - 92) <= 1
                title = bar.locator("h1")
                assert title.evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= (30 if width >= 1200 else 24)
            chip.click()
            expect(dialog).to_be_visible()
            expect(chip).to_have_attribute("aria-expanded", "true")
            expect(dialog.get_by_role("button", name="Close")).to_be_focused()
            expect(dialog.get_by_role("button", name="In use: Lounge TV")).to_be_disabled()
            expect(dialog.get_by_role("button", name="Unavailable TV")).to_be_disabled()
            geometry = dialog.evaluate("""e => {
                const r=e.getBoundingClientRect();
                return {cx:r.x+r.width/2,cy:r.y+r.height/2,w:innerWidth,h:innerHeight,
                        fits:r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight,
                        modal:e.matches(':modal'),overflow:e.scrollWidth>e.clientWidth+1,
                        outsideHeader:!document.getElementById('appBar').contains(e)};
            }""")
            assert geometry["modal"] and geometry["outsideHeader"] and geometry["fits"]
            assert not geometry["overflow"]
            assert abs(geometry["cx"] - geometry["w"]/2) <= 2
            assert abs(geometry["cy"] - geometry["h"]/2) <= 2
            assert bar.bounding_box() == original
            page.keyboard.press("Escape")
            expect(dialog).not_to_be_visible()
            expect(chip).to_have_attribute("aria-expanded", "false")
            expect(chip).to_be_focused()
            chip.click()
            dialog.get_by_role("button", name="Scan again").click()
            expect(dialog).to_be_visible()
            dialog.get_by_role("button", name="W" * 100).click()
            expect(dialog).not_to_be_visible()
            expect(chip).to_have_attribute("aria-expanded", "false")
            assert page.evaluate("window.receiverCalls") == [
                ["/api/receivers", {"op": "scan"}],
                ["/api/receivers", {"op": "scan"}],
                ["/api/receivers", {"op": "scan"}],
                ["/api/receivers", {"op": "select", "id": "next"}],
            ]
            page.evaluate("window.receiverRoom.can_manage_receivers=false")
            chip.click()
            expect(dialog).not_to_be_visible()
            assert len(page.evaluate("window.receiverCalls")) == 4
            assert bar.bounding_box() == original
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_masthead_tagline_has_equal_dash_gaps_and_optical_alignment(server, scheme):
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(color_scheme=scheme, java_script_enabled=False,
                                    service_workers="block", reduced_motion="reduce")
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                document.getElementById("dashboard").hidden = false;
            }""")
            page.evaluate(PAGE_FACTS)
            for width in (320, 360, 361, 390, 400, 401, 406, 410, 411, 760, 761, 1024, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                result = page.locator("#appBar").evaluate("""bar => {
                    const tag=bar.querySelector(".site-tagline"), title=bar.querySelector("h1");
                    const brand=bar.querySelector(".brand");
                    const r=tag.getBoundingClientRect(), t=title.getBoundingClientRect();
                    const style=getComputedStyle(tag), dash=getComputedStyle(tag,"::before");
                    const range=document.createRange();range.selectNodeContents(tag);
                    const first=range.getClientRects()[0], h=bar.getBoundingClientRect();
                    const beforeGap=r.left-t.right, afterGap=first.left-r.left-parseFloat(dash.width);
                    const original=tag.style.top;
                    tag.style.top="0px";
                    const neutral=tag.getBoundingClientRect(), neutralBar=bar.getBoundingClientRect();
                    tag.style.top=original;
                    return {beforeGap,afterGap,under:r.top-t.bottom,indent:r.left-t.left,gap:parseFloat(getComputedStyle(brand).columnGap),
                            offset:r.top-neutral.top,font:parseFloat(style.fontSize),
                            content:dash.content,text:tag.textContent,
                            height:h.height,neutralHeight:neutralBar.height,
                            fits:r.top>=h.top-1&&r.bottom<=h.bottom+1&&r.right<=h.right+1,
                            overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth};
                }""")
                case = (scheme, width, result)
                assert result["text"] == "Media, Automatically", case
                assert result["gap"] > 0, case
                if width <= 410:
                    # Stacked under the wordmark: aligned with it, no leading dash, words whole.
                    assert result["content"] == "none", case
                    assert result["under"] >= -1 and abs(result["indent"]) <= 1, case
                    words = page.locator("#appBar .site-tagline").evaluate(_WORD_LINES)
                    assert words == [1, 1], (case, words)
                else:
                    assert result["content"] == '"-"', case
                    assert abs(result["beforeGap"] - result["gap"]) <= 1, case
                    assert abs(result["afterGap"] - result["gap"]) <= 1, case
                    assert abs(result["beforeGap"] - result["afterGap"]) <= 1, case
                expected_offset = .2 * result["font"] if width > 760 else 0
                assert abs(result["offset"] - expected_offset) <= .5, case
                assert result["height"] == result["neutralHeight"], case
                assert result["fits"] and result["overflow"] <= 1, case
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_enlarged_text_keeps_the_stacked_wordmark_clear_of_donate(server, scheme):
    """At 200% text the title and whole tagline words fit beside Donate (#10174)."""
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(color_scheme=scheme, java_script_enabled=False,
                                    service_workers="block", reduced_motion="reduce")
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                document.getElementById("dashboard").hidden = false;
                document.documentElement.style.fontSize = "200%";
            }""")
            page.evaluate(PAGE_FACTS)
            for width in (320, 360, 361, 390, 400, 401, 406, 410, 411, 430, 480, 559, 560, 561):
                page.set_viewport_size({"width": width, "height": 900})
                result = page.locator("#appBar").evaluate("""bar => {
                    const box = s => bar.querySelector(s).getBoundingClientRect();
                    const title = document.createRange();
                    title.selectNodeContents(bar.querySelector("h1"));
                    return {titleRight: title.getBoundingClientRect().right,
                            taglineRight: box(".site-tagline").right,
                            donateLeft: box("#donateButton").left,
                            brandHeight: box(".brand").height, barHeight: bar.getBoundingClientRect().height,
                            overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth};
                }""")
                case = (scheme, width, result)
                assert result["titleRight"] <= result["donateLeft"] + 1, case
                assert result["taglineRight"] <= result["donateLeft"] + 1, case
                assert result["overflow"] <= 1, case
                assert result["brandHeight"] <= result["barHeight"], case
                words = page.locator("#appBar .site-tagline").evaluate(_WORD_LINES)
                assert words == [1, 1], (case, words)
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_masthead_layout_follows_the_text_size_not_only_the_screen_width(server):
    """Issue 10174: enlarged text stacks the tagline at any width that has no room beside the wordmark."""
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(java_script_enabled=False, service_workers="block",
                                    reduced_motion="reduce")
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                document.getElementById("dashboard").hidden = false;
            }""")
            page.evaluate(PAGE_FACTS)

            def measure(width, percent):
                page.set_viewport_size({"width": width, "height": 900})
                page.evaluate("size => {document.documentElement.style.fontSize = size + '%'}", percent)
                result = page.locator("#appBar").evaluate("""bar => {
                    const box = s => bar.querySelector(s).getBoundingClientRect();
                    const text = document.createRange();
                    text.selectNodeContents(bar.querySelector("h1"));
                    const title = text.getBoundingClientRect(), tagline = box(".site-tagline");
                    const frame = bar.getBoundingClientRect();
                    return {stacked: tagline.left <= title.left + 1, height: frame.height,
                            brand: box(".brand").height, titleRight: title.right, taglineRight: tagline.right,
                            donateLeft: box("#donateButton").left,
                            above: frame.top - Math.min(box("h1").top, tagline.top),
                            below: Math.max(box("h1").bottom, tagline.bottom) - frame.bottom,
                            overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth};
                }""")
                result["words"] = page.locator("#appBar .site-tagline").evaluate(_WORD_LINES)
                return result

            for width in (411, 430, 480, 559, 560, 561, 680, 760):
                usual = measure(width, 100)
                assert not usual["stacked"], (width, usual)  # the default header is unchanged
                for percent in (130, 150, 200):
                    result = measure(width, percent)
                    case = (width, percent, result)
                    assert result["words"] == [1, 1], case
                    assert result["titleRight"] <= result["donateLeft"] + 1, case
                    assert result["taglineRight"] <= result["donateLeft"] + 1, case
                    assert result["overflow"] <= 1, case
                    assert result["height"] == usual["height"], case
                    assert result["brand"] <= result["height"], case
                    assert result["above"] <= 1 and result["below"] <= 1, case
                assert result["stacked"], case
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_enlarged_text_never_scrolls_a_desktop_room_sideways(server):
    """Issue 10229: from 761px up, enlarged text must fit the header instead of widening the page."""
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(java_script_enabled=False, service_workers="block", reduced_motion="reduce")
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                const dashboard = document.getElementById("dashboard");
                dashboard.hidden = false;
                dashboard.setAttribute("data-room-blade", "queuePanel");
                document.getElementById("updateBtn").textContent = "Update available";
                document.getElementById("barNowTitle").textContent = "A long currently playing title";
            }""")
            page.evaluate(PAGE_FACTS)
            for percent in (150, 200):
                page.evaluate("size => {document.documentElement.style.fontSize = size + '%'}", percent)
                for update, playing in ((False, False), (True, False), (False, True), (True, True)):
                    page.evaluate("""([update, playing]) => {
                        document.getElementById("updateBtn").hidden = !update;
                        document.getElementById("barNow").hidden = !playing;
                        window.scPageFacts();
                    }""", [update, playing])
                    for width in (761, 800, 900, 960, 961, 1024, 1200, 1300, 1440):
                        page.set_viewport_size({"width": width, "height": 900})
                        result = page.locator("#appBar").evaluate("""bar => {
                            const rect = n => {const r = n.getBoundingClientRect();
                                return {left:r.left, right:r.right, top:r.top, bottom:r.bottom}};
                            const text = document.createRange();
                            text.selectNodeContents(bar.querySelector("h1"));
                            const controls = [...bar.querySelectorAll("#donateButton,#homeButton,#updateBtn,#barNow")]
                                .filter(n => !n.hidden && getComputedStyle(n).display !== "none");
                            return {title: rect(text), tagline: rect(bar.querySelector(".site-tagline")),
                                controls: controls.map(rect),
                                overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth};
                        }""")
                        case = (percent, update, playing, width, result)
                        assert result["overflow"] <= 1, case
                        for text in (result["title"], result["tagline"]):
                            for control in result["controls"]:
                                assert (text["right"] <= control["left"] + 1 or control["right"] <= text["left"] + 1
                                        or text["bottom"] <= control["top"] + 1
                                        or control["bottom"] <= text["top"] + 1), case
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_the_masthead_holds_the_widest_common_system_font(server, tmp_path):
    """#10477: many Linux desktops show DejaVu Sans, an eighth wider than Noto Sans.

    Chromium gets only DejaVu where it is installed; elsewhere the machine's own fonts are measured.
    """
    from playwright.sync_api import sync_playwright

    env = dict(os.environ)
    fonts = Path("/usr/share/fonts/truetype/dejavu")
    if fonts.is_dir():
        config = tmp_path / "fonts.conf"
        config.write_text(f'<?xml version="1.0"?><fontconfig><dir>{fonts}</dir>'
                          f"<cachedir>{tmp_path / 'cache'}</cachedir>"
                          '<include ignore_missing="yes">/etc/fonts/conf.d</include></fontconfig>', encoding="utf-8")
        env["FONTCONFIG_FILE"] = str(config)
    cases = [(200, width, [], "") for width in (320, 360, 379, 390, 411, 430, 560, 561, 680, 760)]
    cases += [(percent, width, ["updateBtn", "barNow"], "")
              for percent in (125, 150, 200) for width in (961, 1200, 1300, 1440)]
    cases += [(100, width, ["updateBtn", "barTransfers", "barNow"], ".05em") for width in (961, 1024)]
    wrong = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"], env=env)
        try:
            page = browser.new_page(java_script_enabled=False, service_workers="block", reduced_motion="reduce")
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                const dashboard = document.getElementById("dashboard");
                dashboard.hidden = false;
                dashboard.setAttribute("data-room-blade", "queuePanel");
                document.getElementById("updateBtn").textContent = "Update available";
                document.getElementById("barTransferCount").textContent = "2 transfers";
                document.getElementById("barTransferProgress").textContent = "12 MB/s";
                document.getElementById("barNowTitle").textContent = "A long currently playing title";
                document.head.append(Object.assign(document.createElement("style"), {id: "spacing"}));
            }""")
            page.evaluate(PAGE_FACTS)
            for percent, width, shown, spacing in cases:
                page.set_viewport_size({"width": width, "height": 900})
                result = page.evaluate("""([percent, shown, spacing]) => {
                    document.documentElement.style.fontSize = percent + "%";
                    document.getElementById("spacing").textContent =
                        spacing && `#appBar *{letter-spacing:${spacing}!important}`;
                    for (const id of ["updateBtn", "barTransfers", "barNow"])
                        document.getElementById(id).hidden = !shown.includes(id);
                    window.scPageFacts();
                    const bar = document.getElementById("appBar"), root = document.documentElement;
                    const title = document.createRange();
                    title.selectNodeContents(bar.querySelector("h1"));
                    return {sideways: root.scrollWidth - root.clientWidth,
                        underDonate: title.getBoundingClientRect().right
                            - document.getElementById("donateButton").getBoundingClientRect().left,
                        tooTall: bar.querySelector(".brand").getBoundingClientRect().height
                            - bar.getBoundingClientRect().height};
                }""", [percent, shown, spacing])
                if (result["sideways"] > 0 or (not shown and result["underDonate"] > 1)
                        or (width <= 760 and result["tooTall"] > 0)):
                    wrong.append((percent, width, shown, result))
        finally:
            browser.close()
    assert not wrong, wrong


def test_room_home_uses_shared_electric_glass_without_repainting_status():
    from portal_page_finish_css import CSS

    rule = re.search(r"#appBar \.home-btn\{([^}]+)\}", CSS)
    assert rule
    assert "border-radius:var(--sc-radius-button)" in rule.group(1)
    assert "linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to))" in rule.group(1)
    assert "color:var(--button-glass-text)" in rule.group(1)
    assert "#appBar .home-btn:focus-visible{outline:3px solid var(--button-focus)" in CSS
    assert "#appBar #barTransfers{border-radius:var(--sc-radius-sm);background:var(--card);box-shadow:none}" in CSS
    update = re.search(r"#appBar #updateBtn\{([^}]+)\}", CSS)
    assert update and "border-radius:var(--sc-radius-button)" in update.group(1)
    assert "linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to))" in update.group(1)
    assert "#appBar .home-btn{background:var(--button-glass-from);box-shadow:none;filter:none}" in CSS
    assert "html[data-sc-reduce-motion] #appBar .home-btn:active{transform:none}" in CSS


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_home_and_native_picker_share_electric_glass(server, scheme):
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(color_scheme=scheme, java_script_enabled=False,
                                    service_workers="block", reduced_motion="reduce")
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                // Inert picker fixture: no upload or input event is dispatched.
                const picker=document.createElement('input');
                picker.type='file'; picker.id='themeFileProbe';
                document.body.append(picker);
            }""")
            for width in (320, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                for selector, pseudo in (("#homeButton", None), ("#themeFileProbe", "::file-selector-button")):
                    style = page.locator(selector).evaluate(
                        "(el,pseudo) => {const s=getComputedStyle(el,pseudo);return [s.backgroundImage,s.color,s.borderTopLeftRadius]}", pseudo)
                    assert "rgb(16, 45, 73)" in style[0], (selector, style)
                    assert "rgb(21, 63, 102)" in style[0], (selector, style)
                    assert style[1:] == ["rgb(255, 255, 255)", "12px"], (selector, style)
                page.locator("#themeFileProbe").evaluate("el => el.disabled=true")
                assert page.locator("#themeFileProbe").evaluate(
                    "el => getComputedStyle(el,'::file-selector-button').backgroundColor") == "rgb(40, 93, 140)"
                page.locator("#themeFileProbe").evaluate("el => el.disabled=false")
                assert page.locator("#videoFile").evaluate(
                    "el => getComputedStyle(el,'::file-selector-button').display") == "none"
            page.emulate_media(contrast="more")
            assert page.locator("#homeButton").evaluate("el => getComputedStyle(el).backgroundImage") == "none"
            assert page.locator("#themeFileProbe").evaluate(
                "el => getComputedStyle(el,'::file-selector-button').backgroundImage") == "none"
            page.emulate_media(forced_colors="active")
            assert page.locator("#homeButton").evaluate("el => getComputedStyle(el).backgroundImage") == "none"
            assert page.locator("#themeFileProbe").evaluate(
                "el => getComputedStyle(el,'::file-selector-button').backgroundImage") == "none"
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("forced", ["none", "active"])
def test_update_control_geometry_is_state_invariant(server, scheme, forced):
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(color_scheme=scheme, forced_colors=forced,
                                    reduced_motion="reduce", java_script_enabled=False)
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                document.getElementById("dashboard").hidden = false;
                document.getElementById("dashboard").dataset.roomBlade = "findPanel";
                document.getElementById("updateBtn").hidden = false;
            }""")
            page.evaluate(PAGE_FACTS)
            states = [
                ["Up to date", "", "ok", "", False],
                ["Update and restart page", "Ready to install", "warn", "ready", False],
                ["Update ready", "Waiting for room", "warn", "queued", True],
                ["Checking updates…", "", "", "", True],
                ["Updating…", "In progress", "", "", True],
                ["Restarting…", "In progress", "", "", True],
                ["Update status unavailable", "Reconnecting", "warn", "", True],
                ["Restart needed", "", "warn", "", False],
                ["Updates unavailable", "", "", "", True],
                ["Stash my changes and update", "", "warn", "", False],
            ]
            for width in (320, 360, 390, 560, 760, 960, 961, 1100, 1440, 1920):
                page.set_viewport_size({"width": width, "height": 900})
                before = None
                for state in states:
                    result = page.evaluate("""([label, detail, tone, ready, disabled]) => {
                        const b = document.getElementById("updateBtn");
                        b.textContent = label; b.disabled = disabled;
                        b.dataset.build = "v2.8.608 - Gawping-Lance";
                        for (const [key, value] of Object.entries({
                            statusDetail:detail, statusTone:tone, updateReady:ready
                        })) {
                            if(value) b.dataset[key] = value; else delete b.dataset[key];
                        }
                        const rect = b.getBoundingClientRect(), bar = b.closest("header").getBoundingClientRect();
                        const s = getComputedStyle(b), h = getComputedStyle(document.getElementById("homeButton"));
                        return {geometry:[rect.x,rect.y,rect.width,rect.height,bar.height,
                                          s.borderRadius,s.borderWidth,s.borderColor,s.backgroundImage],
                                height:rect.height, radius:s.borderRadius, homeRadius:h.borderRadius,
                                fits:rect.left>=0 && rect.right<=innerWidth+1 &&
                                     rect.top>=bar.top-1 && rect.bottom<=bar.bottom+1,
                                sideways:document.documentElement.scrollWidth-innerWidth,
                                animation:s.animationName};
                    }""", state)
                    case = (scheme, forced, width, state[0], result)
                    assert result["fits"] and result["sideways"] <= 1, case
                    assert result["height"] == 48 and result["animation"] == "none", case
                    assert result["radius"] == result["homeRadius"], case
                    # Forced colours legitimately distinguish disabled controls
                    # through system colours; geometry still cannot change.
                    geometry = result["geometry"] if forced == "none" else result["geometry"][:7]
                    if before is None:
                        before = geometry
                    assert geometry == before, case
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
@pytest.mark.parametrize("projects", [False, True])
@pytest.mark.parametrize("busy", [False, True])
def test_now_playing_label_stays_whole_beside_a_long_tv_name(server, projects, busy):
    """#9788: at 1280 px a long TV name squeezed the chip to "Now pl..."."""
    from playwright.sync_api import sync_playwright
    from portal_receiver_chip import CSS as CHIP_CSS

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block",
                                    java_script_enabled=False)
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.evaluate(PAGE_FACTS)
            result = page.evaluate("""([css, projects, busy]) => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                const dashboard = document.getElementById("dashboard");
                dashboard.hidden = false;
                dashboard.setAttribute("data-room-blade", "queuePanel");
                const style = document.createElement("style");
                style.textContent = css;
                document.head.append(style);
                const chip = document.createElement("button");
                chip.id = "receiverChip";
                chip.className = "receiver-chip";
                chip.textContent = "TV: Living Room Chromecast with Google TV Ultra HD";
                document.getElementById("appBar").append(chip);
                document.getElementById("projectHeaderControl").hidden = !projects;
                for (const node of document.querySelectorAll("#projectHeaderSelect"))
                    { node.hidden = !projects; node.options[0].textContent = "Family film night 2026"; }
                if (busy) {
                    document.getElementById("updateBtn").textContent = "Update available";
                    document.getElementById("updateBtn").hidden = false;
                    document.getElementById("barTransferCount").textContent = "2 transfers";
                    document.getElementById("barTransferProgress").textContent = "12 MB/s";
                    document.getElementById("barTransfers").hidden = false;
                }
                document.getElementById("barNow").hidden = false;
                document.getElementById("barNowTitle").textContent = "A long currently playing title";
                window.scPageFacts();
                const label = document.querySelector(".bar-now-label").getBoundingClientRect();
                const text = document.querySelector(".bar-now-text").getBoundingClientRect();
                const now = document.getElementById("barNow").getBoundingClientRect();
                const root = document.documentElement;
                return {label: label.width, labelRight: label.right, textRight: text.right, now: now.width,
                        chip: chip.getBoundingClientRect().width,
                        overflow: root.scrollWidth - root.clientWidth};
            }""", [CHIP_CSS, projects, busy])
            # Room for the whole label and the ellipsis of a shortened title after it.
            assert result["textRight"] >= result["labelRight"] + 12, result
            assert result["overflow"] <= 0, result
        finally:
            browser.close()
