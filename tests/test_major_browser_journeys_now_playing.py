"""The Now Playing card meets #2076 in a real headless browser, on a phone and a desktop.

Acceptance: a compact readable title (release names cleaned, full filename kept),
one visible timeline, no fake 100% and a stated reason when the length is unknown,
transport and volume kept apart, diagnostics collapsed, 44 px controls and no
sideways scrolling at 320 px. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

import accent

from browser_journeys import DURATION, OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

RELEASE = "/media/The.Expanse.S02E05.Home.1080p.AMZN.WEB-DL.DDP5.1.H.264-NTb[eztv].mkv"
FILENAME = RELEASE.rsplit("/", 1)[1]

CARD = r"""() => {
  const shown = el => !!el && !el.hidden && el.offsetParent !== null
    && getComputedStyle(el).visibility !== 'hidden';
  const card = document.getElementById('playback');
  const title = document.getElementById('title');
  const progress = document.getElementById('progress');
  const seek = document.getElementById('seek');
  const help = document.getElementById('seekHelp');
  const lines = title.getBoundingClientRect().height / parseFloat(getComputedStyle(title).lineHeight);
  return {
    title: title.textContent, fullName: title.title, titleLines: Math.round(lines * 10) / 10,
    sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth
      + card.scrollWidth - card.clientWidth,
    progress: shown(progress), progressValue: progress.value, progressMax: progress.max,
    seek: shown(seek) && !seek.disabled,
    reason: shown(help) ? help.textContent.trim() : '',
    duration: document.getElementById('duration').textContent.trim(),
    small: [...card.querySelectorAll('button,input,select,summary,a')].filter(shown)
      .map(el => [el.id || el.dataset.action || el.textContent.trim().slice(0, 24),
                  Math.round(el.getBoundingClientRect().width), Math.round(el.getBoundingClientRect().height)])
      .filter(([, w, h]) => w < 44 || h < 44),
    openDiagnostics: [...card.querySelectorAll('details')].filter(d => d.open && shown(d) && shown(d.querySelector('summary')))
      .map(d => d.querySelector('summary').textContent),
    volumeInTransport: !!card.querySelector('.np-transport #volume'),
    transport: shown(card.querySelector('.np-transport')), volume: shown(document.getElementById('volume')),
  };
}"""


def _room(known: bool) -> Room:
    room = Room([RELEASE])
    room.app._cast_path(RELEASE, 42.0)
    if not known:
        reported = room.app.status

        def no_length() -> dict:
            status = reported()
            status["duration"], status["can_seek"] = 0, False
            return status
        room.app.status = no_length
    return room


@pytest.mark.parametrize("viewport", [(320, 800), (1280, 900)], ids=["phone-320", "desktop"])
@pytest.mark.parametrize("known", [True, False], ids=["known-length", "unknown-length"])
def test_now_playing_card_is_compact_honest_and_reachable(viewport, known):
    room = _room(known)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            ann.open("homePanel")
            page = ann.page
            page.wait_for_function("() => document.getElementById('state').textContent.trim() === 'Playing'")
            card = page.evaluate(CARD)

            assert card["title"] == "The Expanse · S02 E05 · Home", card["title"]
            assert card["fullName"] == FILENAME, "the full filename stays available"
            assert card["titleLines"] <= 3.05, f"title takes {card['titleLines']} lines"
            assert card["sideways"] == 0, "the card scrolls sideways"
            assert card["small"] == [], f"controls under 44 px: {card['small']}"
            assert card["openDiagnostics"] == [], "diagnostics start collapsed"
            assert card["transport"] and card["volume"] and not card["volumeInTransport"]

            assert card["seek"] != card["progress"], f"exactly one timeline is shown: {card}"
            if known:
                assert card["seek"] and card["duration"] == "10:00"
                assert card["reason"] == ""
            else:
                assert card["progress"] and not card["seek"]
                assert float(card["progressValue"]) < float(card["progressMax"]), "never a fake 100%"
                assert card["duration"] not in ("", "0:00", "10:00"), card["duration"]
                assert "duration" in card["reason"].lower() or "length" in card["reason"].lower(), card["reason"]
            ann.assert_clean()
    finally:
        room.close()


def test_known_length_seek_moves_playback_and_the_timeline():
    room = _room(True)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 800))
            ann.open("homePanel")
            page = ann.page
            page.wait_for_function("() => !document.getElementById('seek').disabled")
            page.eval_on_selector("#seek", """el => {
              el.value = String(el.max * 0.5);
              el.dispatchEvent(new Event('input', {bubbles: true}));
              el.dispatchEvent(new Event('change', {bubbles: true}));
            }""")
            page.wait_for_function(f"() => Number(document.getElementById('seek').value) >= {DURATION * 0.5 - 1}")
            deadline = page.evaluate("Date.now()") + 8000
            while abs(room.app.position - DURATION * 0.5) > 2 and page.evaluate("Date.now()") < deadline:
                page.wait_for_timeout(100)
            assert abs(room.app.position - DURATION * 0.5) <= 2, room.app.position
            assert room.app.now_playing == RELEASE and room.app.state == "PLAYING"
            ann.assert_clean()
    finally:
        room.close()


def _hex(colour: str) -> str:
    """``rgb(1, 2, 3)`` as ``#010203``; a see-through colour is an error."""
    return "#%02x%02x%02x" % tuple(int(part) for part in colour.removeprefix("rgb(").rstrip(")").split(","))


@pytest.mark.parametrize("viewport", [(320, 800), (1440, 900)])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_live_transport_shares_primary_paint_and_respects_motion(viewport, scheme):
    room = _room(True)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Theme guest", viewport)
            guest.open("homePanel")
            page = guest.page
            page.wait_for_function("() => document.getElementById('state').textContent.trim() === 'Playing'")
            page.emulate_media(color_scheme=scheme, reduced_motion="no-preference")
            page.locator("#npFine summary").click()
            # Exact full paint parity with the ordinary primary action, not
            # just a matching gradient. Force availability only inside this
            # synchronous style probe; never send a playback command.
            page.mouse.move(0, 0)
            page.emulate_media(reduced_motion="reduce")
            transport = page.evaluate("""() => {
                const paint = el => {
                    const s = getComputedStyle(el);
                    return [s.backgroundImage,s.color,s.borderTopColor,s.borderTopWidth,
                            s.borderRadius,s.boxShadow,s.fontWeight];
                };
                const reference = document.getElementById('liveLinkGo');  // Add: the bright one since #10652
                const original = reference.disabled;
                reference.disabled = false;
                const expected = paint(reference);
                reference.disabled = original;
                return [...document.querySelectorAll('#playback .np-transport button')].map(el => {
                    const disabled = el.disabled;
                    try {
                        el.disabled = false;
                        return {id:el.dataset.action, secondary:el.classList.contains('secondary'),
                                actual:paint(el), expected};
                    } finally { el.disabled = disabled; }
                });
            }""")
            assert [row["id"] for row in transport] == ["previous", "play_pause", "stop", "next"]
            for row in transport:
                assert not row["secondary"], row
                assert row["actual"] == row["expected"], row
                assert row["actual"][3] == "2px" and row["actual"][5] != "none", row
            page.emulate_media(reduced_motion="no-preference")
            roles = page.evaluate("""() => {
                const controls = [...document.querySelectorAll('#playback .np-transport button, #playback .np-skip button, #playback .np-audio button, #playback .np-secondary button')];
                return controls.map(el => {
                    const s = getComputedStyle(el);
                    return {id: el.id || el.dataset.action, role: el.dataset.entryAction,
                        disabled: el.disabled, gradient: s.backgroundImage, fill: s.backgroundColor,
                        radius: s.borderTopLeftRadius, ink: s.color, shadow: s.boxShadow,
                        width: el.getBoundingClientRect().width, height: el.getBoundingClientRect().height};
                });
            }""")
            assert [control["id"] for control in roles] == [
                "previous", "play_pause", "stop", "next",
                "seekBackTen", "seekForwardTen", "toggleMute",
                "seekBackThirty", "seekForwardThirty", "pictureOpen"]
            for control in roles:
                assert control["role"] == "true" and control["radius"] == "12px", control
                assert control["height"] >= 44 and control["width"] >= 44, control
                persistent = control["id"] in {"previous", "play_pause", "next", "stop"}
                if control["disabled"] and not persistent:
                    assert control["gradient"] == "none", control
                    # Greyed-out buttons keep a soft blue glow (#9978), smaller than an enabled one.
                    assert "0px 0px 9px" in control["shadow"], control
                    assert control["fill"] == "rgb(40, 93, 140)", control
                else:
                    assert "rgb(36, 227, 237)" in control["gradient"], control
                    assert "rgb(80, 173, 255)" in control["gradient"], control
                    assert control["ink"] == "rgb(7, 27, 45)", control

            # Test shared paint and press states using inert controls in the actual room DOM.
            # No click can dispatch a playback or acquisition command.
            page.evaluate("""() => {
                const box = document.createElement('div');
                box.id = 'themeMotionProbe';
                for (const [id, primary] of [['themePrimaryProbe', true], ['themeSecondaryProbe', false]]) {
                    const b = document.createElement('button');
                    b.type = 'button'; b.id = id; b.textContent = id;
                    if (primary) b.dataset.entryAction = 'true'; else { b.className = 'secondary'; b.dataset.entrySkip = ''; }  // opt out of the main style (#9978)
                    box.append(b);
                }
                document.getElementById('playback').append(box);
            }""")
            secondary = page.locator("#themeSecondaryProbe")
            assert secondary.evaluate("e => getComputedStyle(e).borderTopLeftRadius") == "12px"
            assert "rgb(16, 45, 73)" in secondary.evaluate("e => getComputedStyle(e).backgroundImage")
            # Chromium can report :active inconsistently during headless pointer input.
            # Force CSS pseudo-states via CDP, without dispatching any commands.
            cdp = page.context.new_cdp_session(page)
            try:
                cdp.send("DOM.enable")
                cdp.send("CSS.enable")
                root = cdp.send("DOM.getDocument")["root"]["nodeId"]
                nodes = {selector: cdp.send("DOM.querySelector", {"nodeId": root, "selector": selector})["nodeId"]
                         for selector in ("#themePrimaryProbe", "#themeSecondaryProbe")}
                for motion in ("os", "user"):
                    page.emulate_media(reduced_motion="reduce" if motion == "os" else "no-preference")
                    page.evaluate("(user) => document.documentElement.toggleAttribute('data-sc-reduce-motion', user)",
                                  motion == "user")
                    for selector, node in nodes.items():
                        cdp.send("CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": ["hover", "active"]})
                        try:
                            assert page.locator(selector).evaluate("e => getComputedStyle(e).transform === 'none'")
                        finally:
                            cdp.send("CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": []})
                page.emulate_media(contrast="more")
                for selector, node in nodes.items():
                    cdp.send("CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": ["hover", "active"]})
                    try:
                        assert page.locator(selector).evaluate("e => getComputedStyle(e).filter === 'none' && getComputedStyle(e).boxShadow === 'none'")
                    finally:
                        cdp.send("CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": []})
            finally:
                cdp.detach()
            page.evaluate("document.getElementById('themeMotionProbe').remove()")
            assert room.app.now_playing == RELEASE and room.app.state == "PLAYING"
            guest.assert_clean()
    finally:
        room.close()

@pytest.mark.parametrize("viewport", [(320, 800), (1440, 900)])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_idle_transport_stays_primary_without_enabling_unavailable_commands(viewport, scheme):
    """Actual idle status as in the owner screenshot; no fake enabled buttons."""
    from playwright.sync_api import expect

    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Idle transport", viewport)
            guest.open("homePanel")
            page = guest.page
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            page.wait_for_function("() => document.getElementById('title').textContent === 'Nothing playing'")
            controls = page.locator("#playback .np-transport button")
            expect(controls).to_have_count(4)
            for button in controls.all():
                expect(button).to_be_disabled()
            expect(page.locator("#identifyExternal")).to_be_disabled()
            page.mouse.move(0, 0)
            paint = page.evaluate("""() => {
                const read = el => {
                    const s = getComputedStyle(el);
                    return [s.backgroundImage,s.color,s.borderTopColor,s.borderTopWidth,
                            s.borderRadius,s.boxShadow,s.opacity];
                };
                return {primary:read(document.getElementById('liveLinkGo')),  // Add: the bright one since #10652
                        transport:[...document.querySelectorAll('#playback .np-transport button')].map(read),
                        identify:read(document.getElementById('identifyExternal'))};
            }""")
            assert "rgb(36, 227, 237)" in paint["primary"][0]
            assert "rgb(80, 173, 255)" in paint["primary"][0]
            assert paint["primary"][5] != "none"
            assert all(style == paint["primary"] for style in paint["transport"]), paint
            assert paint["identify"][0] == "none", paint
            assert "0px 0px 9px" in paint["identify"][5], paint  # the soft greyed-out glow (#9978)
            # "Choose a file to cast" is ready to press, easy to read and quieter than Add (#10652).
            choose = page.locator("#uploadCastNow")
            expect(choose).to_be_visible()
            expect(choose).to_be_enabled()
            image, glow, text, fill = choose.evaluate("""el => {
                const s = getComputedStyle(el);
                return [s.backgroundImage, s.boxShadow, s.color, s.backgroundColor];
            }""")
            assert image == "none" and glow == "none", (image, glow)
            assert accent.contrast_ratio(_hex(text), _hex(fill)) >= 4.5, (text, fill)
            before = list(room.app.actions)
            controls.evaluate_all("buttons => buttons.forEach(b => b.click())")
            assert not any(a in {"previous", "play_pause", "next", "stop"}
                           for a in room.app.actions[len(before):])
            guest.assert_clean()
    finally:
        room.close()
