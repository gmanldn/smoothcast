"""Cast & add leads the Live pane in one compact row; the Companion offer is a slim strip (#5490)."""
# Snapshot repair: the develop commits named in the ship message carry the real fixes (Fast-gate recorded).
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import portal  # noqa: E402
import sender_companion_files  # noqa: E402
from portal_page_css import CSS  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - optional browser dependency
    sync_playwright = None

QUICK = "#dashboard #homePanel #playback #quickCastCard"
OFFER = "#dashboard #homePanel #companionOffer"
ACTIONS = ("uploadCastNow", "openLocalNow", "homeAddToggle", "homeChooseScreen", "identifyExternal")


def _player() -> str:
    html = portal._HTML
    start = html.index('<section id="playback"')
    return html[start:html.index("</section>", start)]


def _rule(selector: str) -> str:
    """Declarations of the first (top-level, not media-scoped) rule for exactly ``selector``."""
    top = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*\s*\}", "", CSS)
    found = re.findall(r"(?:^|[}\n])" + re.escape(selector) + r"\{([^}]*)\}", top)
    assert found, selector
    return found[0]


def test_cast_and_add_is_the_first_thing_in_the_player_card():
    player = _player()
    order = ['id="playbackHeading"', 'id="quickCastCard"', 'id="quickCastStatus"', 'id="homeActions"',
             'class="np-overview"', 'id="title"', 'id="livePoster"', 'class="np-timeline"', 'class="actions np-transport"']
    at = [player.index(part) for part in order]
    assert at == sorted(at), list(zip(order, at))


def test_recovery_notice_still_precedes_cast_and_add():
    player = _player()
    assert player.index('id="recoveryBanner"') < player.index('id="recoverCast"') < player.index('id="quickCastCard"')


def test_the_card_keeps_one_copy_of_each_action_in_reading_order():
    player = _player()
    card = player[player.index('id="quickCastCard"'):player.index('id="homeActions"')]
    for ident in ACTIONS:
        assert portal._HTML.count(f'id="{ident}"') == 1 and f'id="{ident}"' in card
    at = [card.index(f'id="{ident}"') for ident in ACTIONS]
    assert at == sorted(at)
    assert "<h3" not in card and 'aria-label="Cast and add media"' in card  # Now Playing is the pane title
    assert 'aria-controls="homeActions"' in card and 'aria-describedby="quickCastStatus"' in card


def test_add_options_open_directly_under_the_row_that_toggles_them():
    player = _player()
    between = player[player.index('id="quickCastStatus"'):player.index('id="homeActions"')]
    assert between.count("<div") == 1  # only the options group itself opens here
    assert re.search(r'<div class="home-actions" id="homeActions"[^>]* hidden>', player)


def test_compact_row_distributes_five_equal_actions_across_the_card():
    card = _rule(QUICK)
    assert "display:grid" in card and "grid-template-columns:minmax(0,1fr)" in card
    assert "align-items:center" in card and "border-bottom:var(--hair)" in card and "border-top" not in card
    assert "margin:0 0 var(--sc-space-sm)" in card and "padding:0 0 var(--sc-space-sm)" in card
    assert "grid-template-columns:repeat(5,minmax(0,1fr))" in _rule(QUICK + " .actions")
    assert "grid-column:1/-1" in _rule(QUICK + ">p")


def test_compact_row_keeps_touch_targets_and_wraps_long_labels():
    rule = _rule(QUICK + " .primary-action,#dashboard #homePanel #playback #quickCastCard [data-entry-action]")
    assert "min-height:44px" in rule and "white-space:normal" in rule and "overflow-wrap:anywhere" in rule


def test_phone_keeps_the_row_under_the_transport_and_pairs_the_actions():
    phone = re.search(r"@media\(max-width:760px\)\{#dashboard #homePanel #playback\{display:flex;flex-direction:column\}(.*?)\}\}\n", CSS)
    assert phone, "phone layout for Cast & add"
    rules = phone.group(1) + "}"
    assert QUICK + ">*,#dashboard #homePanel #playback>#homeActions{order:1}" in rules
    assert QUICK + ">#liveLinkForm{order:0;" in rules   # owner, 1 January 2027: pasting leads on phones too
    assert "#dashboard #homePanel #playback>#livePlaybackExtras{order:2}" in rules
    assert QUICK + "{display:contents}" in rules
    assert QUICK + " .actions{grid-template-columns:repeat(2,minmax(0,1fr));" in rules
    assert "border-top:var(--hair)" in rules
    assert "#dashboard #homePanel #playback>#recoverCast{align-self:flex-start}" in rules


def test_cast_and_add_uses_tokens_not_raw_spacing_or_colour():
    for selector in (QUICK, QUICK + " .actions", QUICK + ">p", OFFER, OFFER + " h2", OFFER + " p",
                     OFFER + " .actions", OFFER + " .actions button"):
        rule = _rule(selector)
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rule), selector
        assert not re.search(r"(?:gap|padding|margin)[^;]*\b(?:4|8|12|16|22)px", rule), selector


def test_companion_offer_is_a_slim_strip_with_actions_beside_the_copy():
    card = _rule(OFFER)
    assert "grid-template-columns:minmax(0,1fr) max-content" in card and "align-items:center" in card
    assert "padding:var(--sc-space-sm) var(--sc-space-md)" in card and "box-shadow:none" in card
    assert "font-size:1rem" in _rule(OFFER + " h2")
    copy = _rule(OFFER + " p")
    assert "font-size:.84rem" in copy and "color:var(--muted)" in copy and "max-width:92ch" in copy
    actions = _rule(OFFER + " .actions")
    assert "grid-column:2" in actions and "grid-row:1/span 2" in actions and "display:flex" in actions
    button = _rule(OFFER + " .actions button")
    assert "min-height:44px" in button and "width:auto" in button


def test_companion_offer_stacks_on_a_phone_with_both_answers_side_by_side():
    phone = re.search(r"@media\(max-width:760px\)\{" + re.escape(OFFER) + r"\{grid-template-columns:minmax\(0,1fr\)\}"
                      + re.escape(OFFER) + r" \.actions\{grid-column:1;grid-row:auto\}"
                      + re.escape(OFFER) + r" \.actions button\{([^}]*)\}\}", CSS)
    assert phone, "phone layout for the Companion offer"
    assert phone.group(1) == "flex:1 1 0;min-width:0;padding:0 var(--sc-space-sm);white-space:normal"


def test_companion_offer_keeps_its_wording_consent_and_place():
    script = sender_companion_files.OFFER_SCRIPT
    assert 'h.textContent="See the title, artwork and length of tabs you cast"' in script
    assert "web addresses or history" in script and "linked host" in script
    assert 'card.id="companionOffer"' in script and "at.after(card)" in script
    assert 'at=document.getElementById("playback")' in script
    assert 'yes.textContent="Set up the Companion"' in script and 'no.textContent="Not now"' in script


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed")
    with sync_playwright() as pw:
        try:
            chromium = pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed: {exc}")
        yield chromium
        chromium.close()


REVEAL = """() => {
  document.getElementById('scBoot')?.remove();
  document.documentElement.classList.remove('sc-boot');
  document.getElementById('login').hidden = true;
  document.getElementById('dashboard').hidden = false;
  for (const s of document.querySelectorAll('#dashboard>section')) s.hidden = s.id !== 'homePanel';
}"""
BOXES = """() => {
  const box = (sel) => { const e = document.querySelector(sel); if (!e) return null;
    const r = e.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, h: r.height, w: r.width}; };
  const all = (sel) => [...document.querySelectorAll(sel)].map((e) => { const r = e.getBoundingClientRect();
    return {id: e.id, top: r.top, left: r.left, right: r.right, h: r.height, w: r.width,\n      overflowX: e.scrollWidth-e.clientWidth, overflowY: e.scrollHeight-e.clientHeight}; });
  return {card: box('#quickCastCard'), paste: box('#liveLinkForm'), row: box('#quickCastCard .actions'), preview: box('#playback .np-overview'), heading: box('#playbackHeading'), title: box('#title'), player: box('#playback'), nav: box('#dashboard > nav a'),
          transport: box('#playback .np-transport'), fine: box('#npFine'), actions: all('#quickCastCard .actions>*'),
          offer: box('#companionOffer'), offerHeading: box('#companionOffer h2'), offerCopy: box('#companionOffer p'),
          answers: all('#companionOffer .actions button'),
          offerHeadingPx: parseFloat(getComputedStyle(document.querySelector('#companionOffer h2')).fontSize),
          scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth};
}"""


def _measure(browser, width: int, scheme: str = "dark") -> dict:
    page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme=scheme)
    try:
        page.route("**/*", lambda route: route.abort())  # the page must not reach any room
        page.set_content(portal._page(host_client=True).decode(), wait_until="domcontentloaded")
        page.evaluate(REVEAL)
        page.locator("#companionOffer").wait_for()
        return page.evaluate(BOXES)
    finally:
        page.close()


@pytest.mark.parametrize("scheme", ["dark", "light"])
@pytest.mark.parametrize("width", [1280, 1024])
def test_wide_live_pane_shows_cast_and_add_in_one_row_above_the_title(browser, monkeypatch, width, scheme):
    monkeypatch.setattr(sender_companion_files, "offer_pending", lambda root=None: True)
    m = _measure(browser, width, scheme)
    card, actions = m["card"], m["actions"]
    assert card["top"] < m["title"]["top"] < m["transport"]["top"]
    assert card["top"] - m["player"]["top"] < 70  # directly under the Now Playing heading
    assert len(actions) == 5 and len({round(a["top"]) for a in actions}) == 1  # one row
    assert tuple(a["id"] for a in sorted(actions, key=lambda a: (round(a["top"]), a["left"]))) == ACTIONS
    assert m["heading"]["bottom"] <= actions[0]["top"] + 1
    assert abs(card["left"] - actions[0]["left"]) <= 1 and abs(card["right"] - actions[-1]["right"]) <= 1
    # The wide nav is a rail whose items are taller than a button: the five actions only
    # match each other, and keep the 44 px touch target (asserted below).
    assert max(a["h"] for a in actions) - min(a["h"] for a in actions) <= 1, actions
    assert max(a["w"] for a in actions) - min(a["w"] for a in actions) < 2
    gaps = [b["left"] - a["right"] for a, b in zip(actions, actions[1:])]
    assert min(gaps) > 0 and max(gaps) - min(gaps) <= 1
    assert all(a["overflowX"] <= 1 and a["overflowY"] <= 1 for a in actions), actions
    # layout-limit: the 56px paste box (#10652), one row of actions and one hint line; 145px leaves ~10px for font metrics
    assert card["h"] <= 145, card
    assert m["scrollWidth"] <= m["clientWidth"]


@pytest.mark.parametrize("width", [760, 390, 320])
def test_phone_live_pane_keeps_transport_first_and_pairs_the_actions(browser, monkeypatch, width):
    monkeypatch.setattr(sender_companion_files, "offer_pending", lambda root=None: True)
    m = _measure(browser, width)
    actions = m["actions"]
    assert m["heading"]["bottom"] <= m["paste"]["top"] + 1 and m["paste"]["bottom"] <= m["preview"]["top"]  # paste first
    assert m["title"]["top"] < m["transport"]["top"] < m["row"]["top"]  # play/pause stays on the first screen
    assert m["row"]["bottom"] <= m["fine"]["top"] + 1  # options and diagnostics still close the card
    assert tuple(a["id"] for a in sorted(actions, key=lambda a: (round(a["top"]), a["left"]))) == ACTIONS
    assert m["heading"]["bottom"] <= actions[0]["top"] + 1  # label above the grid
    assert round(actions[0]["top"]) == round(actions[1]["top"]) < round(actions[2]["top"]) == round(actions[3]["top"])
    assert round(actions[0]["left"]) == round(actions[2]["left"]) < round(actions[1]["left"]) == round(actions[3]["left"])
    assert all(a["h"] >= 44 for a in actions)
    assert all(a["right"] <= m["player"]["right"] + 1 for a in actions)
    assert m["scrollWidth"] <= m["clientWidth"]


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_wide_companion_offer_is_a_strip_with_answers_on_the_right(browser, monkeypatch, scheme):
    monkeypatch.setattr(sender_companion_files, "offer_pending", lambda root=None: True)
    m = _measure(browser, 1280, scheme)
    offer, answers = m["offer"], m["answers"]
    assert offer["top"] >= m["player"]["bottom"]  # still directly after the player
    # layout-limit: the Companion offer is a slim strip, not the old 197px hero card; 120px leaves ~15px for fonts
    assert offer["h"] <= 120, offer
    assert m["offerHeadingPx"] <= 17
    assert len(answers) == 2 and round(answers[0]["top"]) == round(answers[1]["top"])
    assert answers[0]["left"] >= m["offerCopy"]["right"] - 1  # beside the copy, not under it
    assert all(a["h"] >= 44 for a in answers) and answers[1]["right"] <= offer["right"]
    assert offer["top"] <= answers[0]["top"] and answers[0]["top"] + answers[0]["h"] <= offer["bottom"]


@pytest.mark.parametrize("width", [390, 320])
def test_phone_companion_offer_stacks_copy_over_two_equal_answers(browser, monkeypatch, width):
    monkeypatch.setattr(sender_companion_files, "offer_pending", lambda root=None: True)
    m = _measure(browser, width)
    offer, answers = m["offer"], m["answers"]
    assert m["offerHeading"]["bottom"] <= m["offerCopy"]["top"] + 1 and m["offerCopy"]["bottom"] <= answers[0]["top"] + 1
    assert round(answers[0]["top"]) == round(answers[1]["top"]) and abs(answers[0]["w"] - answers[1]["w"]) <= 3
    assert all(a["h"] >= 44 for a in answers) and answers[1]["right"] <= offer["right"]
    assert m["scrollWidth"] <= m["clientWidth"]


def test_lower_live_disclosures_have_compact_and_expanded_layout_contract():
    assert "display:flex;flex-wrap:wrap;align-items:flex-start" in _rule(
        "#dashboard #homePanel #playback>#livePlaybackExtras")
    assert "display:none" in _rule("#dashboard #homePanel #playback #livePlaybackExtras>details[hidden]")
    assert "flex:1 0 100%" in _rule("#dashboard #homePanel #playback #livePlaybackExtras>details[open]")
    assert "min-height:44px" in _rule("#dashboard #homePanel #playback #livePlaybackExtras>details>summary")


@pytest.mark.parametrize("width", [1280, 390, 320])
@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_lower_live_uses_width_and_only_expands_open_disclosure(browser, width, scheme):
    page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme=scheme)
    try:
        page.route("**/*", lambda route: route.abort())
        page.set_content(portal._page(host_client=True).decode(), wait_until="domcontentloaded")
        page.evaluate(REVEAL)
        page.evaluate("""() => {
          const local=document.getElementById('localPreview');
          local.hidden=false;local.open=false;
        }""")
        measure = """() => {
          const box=e=>{const r=e.getBoundingClientRect();return {
              x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,bottom:r.bottom};};
          const extras=document.getElementById('livePlaybackExtras'),footer=document.getElementById('homeFooter');
          const rows=el=>[...el.querySelectorAll(':scope > details:not([hidden])')].map(d=>({
            ...box(d),summary:box(d.querySelector('summary')),open:d.open}));
          return {extras:box(extras),footer:box(footer),items:rows(extras),room:rows(footer),
              scroll:document.documentElement.scrollWidth,client:document.documentElement.clientWidth};
        }"""
        m = page.evaluate(measure)
        assert len(m["items"]) == len(m["room"]) == 3
        for panel, items in ((m["extras"], m["items"]), (m["footer"], m["room"])):
            assert all(i["summary"]["h"] >= 44 for i in items)
            assert all(i["x"] >= panel["x"] - 1 and i["right"] <= panel["right"] + 1 for i in items)
            assert not any(i["open"] for i in items)
        assert m["scroll"] <= m["client"] + 1
        if width == 1280:
            assert len({round(i["y"]) for i in m["items"]}) == 1
            assert len({round(i["y"]) for i in m["room"]}) == 1
            assert m["extras"]["h"] <= 80 and m["footer"]["h"] <= 80
        elif m["extras"]["w"] >= 264:
            assert len({round(i["y"]) for i in m["items"]}) == 2
            # layout-limit: two 44px disclosure rows plus spacing; 125px allows 37px of padding, gap and font slack
            assert m["extras"]["h"] <= 125
        page.locator("#npFine > summary").click()
        expanded = page.evaluate(measure)
        assert expanded["items"][1]["open"]
        assert abs(expanded["items"][1]["w"] - expanded["extras"]["w"]) <= 1
        assert expanded["scroll"] <= expanded["client"] + 1
        page.locator("#npFine > summary").click()
        page.evaluate("document.getElementById('localPreview').hidden=true")
        hidden = page.evaluate(measure)
        assert len(hidden["items"]) == 2
        if width == 1280:
            assert hidden["extras"]["h"] <= 80
            assert hidden["items"][0]["w"] > m["items"][1]["w"]
    finally:
        page.close()
