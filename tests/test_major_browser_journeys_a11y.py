"""WCAG 2.1 AA ratchet for the web room in a real headless browser (#3456).

The web room replaces the GTK window on every platform (#2007), so what the browser
renders is what must be accessible. ``test_web_a11y_names.py`` reads the served HTML and
``test_design_tokens.py`` checks token pairs; neither sees script-built controls, the real
composited backdrop (alpha layers, gradients, opacity), focus styles or the tab order.
These journeys do, in every room section, in dark and light, at phone and desktop widths:

- 2.1.1 keyboard: every visible, enabled control is a Tab stop, or a roving-tabindex tab
  reached with the arrow keys inside its ``tablist``;
- 2.4.7 / 1.4.11 focus visible: each Tab stop draws an outline or ring that contrasts at
  least 3:1 with what is behind it;
- 4.1.2 name: every control has an accessible name; symbol-only buttons need
  ``aria-label``; no field is named only by its placeholder;
- 1.4.3 contrast: visible, active text and placeholders reach 4.5:1 (3:1 large).

``test_checkers_catch_planted_failures`` keeps the checkers honest: each one must flag a
planted violation, so a clean run cannot be vacuous. Run through
``scripts/ci/major_browser_smoke.py``; skips fail the gate.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown, wait_until

SETTLED = "() => document.fonts.ready.then(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))))"  # fonts loaded + two frames: layout and transitions-start have run

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

TRACKS = [f"/private/a11y-journey/track{i}.mp3" for i in range(3)]
PANELS = ("homePanel", "queuePanel", "findPanel", "mediaPanel", "audioPanel", "peoplePanel",
          "meshPanel", "advancedPanel")
# Shrink-only exemptions: control id -> reason. A stale entry fails.
REACH_EXEMPT: dict[str, str] = {}
CONTRAST_EXEMPT: dict[str, str] = {}

# Installs window.__a11y. Pure reads of computed style; it never changes the page.
LIB = r"""
(() => {
  const parse = c => {
    let m = c && c.match(/^rgba?\(([^)]+)\)$/);
    if (m) { const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(Number); return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; }
    m = c && c.match(/^color\(srgb ([^)]+)\)$/);
    if (m) { const p = m[1].split(/[\s\/]+/).filter(Boolean).map(Number); return [p[0]*255, p[1]*255, p[2]*255, p.length > 3 ? p[3] : 1]; }
    return null;
  };
  const over = (top, under) => { const a = top[3]; return [0, 1, 2].map(i => top[i]*a + under[i]*(1 - a)).concat([1]); };
  const lum = c => { const ch = c.slice(0, 3).map(v => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v + 0.055)/1.055, 2.4); });
    return 0.2126*ch[0] + 0.7152*ch[1] + 0.0722*ch[2]; };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05)/(Math.min(x, y) + 0.05); };
  const shown = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (!(r.width > 0 && r.height > 0) || s.visibility === 'hidden' || el.closest('[hidden],[inert],[aria-hidden=true]')) return false;
    // Collapsed queue rows keep their subtree laid out inside a clipped 0fr
    // wrapper while animating opacity to 0; their text is not shown to anyone.
    for (let e = el; e; e = e.parentElement) if (Number(getComputedStyle(e).opacity) === 0) return false;
    return true; };
  const disabled = el => Boolean(el.closest('button:disabled,input:disabled,select:disabled,textarea:disabled,fieldset:disabled,[aria-disabled=true]'));
  // Every backdrop the text can sit on: each background layer from the root up, a gradient
  // contributing each stop, so the worst stop decides. An image we cannot read is unknown.
  const backdrops = el => {
    const chain = []; for (let e = el; e; e = e.parentElement) chain.unshift(e);
    let cands = [[255, 255, 255, 1]];
    for (const e of chain) {
      const s = getComputedStyle(e), bg = parse(s.backgroundColor), img = s.backgroundImage;
      if (bg && bg[3] > 0) cands = bg[3] >= 0.999 ? [bg.slice(0, 3).concat([1])] : cands.map(c => over(bg, c));
      if (img && img !== 'none') {
        if (/url\(/.test(img)) return null;
        const stops = (img.match(/(rgba?\([^)]*\)|color\(srgb [^)]*\))/g) || []).map(parse).filter(Boolean);
        // A gradient paints over the whole box, so the backdrop is each stop over what lies
        // beneath it, never the bare layer beneath (translucent stops included).
        if (!stops.length) return null;
        const next = []; for (const c of cands) for (const st of stops) next.push(over(st, c));
        cands = next;
      }
    }
    return cands;
  };
  const opacity = el => { let op = 1; for (let e = el; e; e = e.parentElement) op *= Number(getComputedStyle(e).opacity); return op; };
  const worst = (fg, el) => { const bgs = backdrops(el); if (!fg || !bgs) return null;
    fg = fg.slice(0, 3).concat([fg[3]*opacity(el)]); let w = 99; for (const b of bgs) w = Math.min(w, ratio(over(fg, b), b)); return w; };
  const need = s => { const size = parseFloat(s.fontSize), bold = Number(s.fontWeight) >= 700; return (size >= 24 || (bold && size >= 18.66)) ? 3 : 4.5; };
  const where = el => el.id || (el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.split(' ')[0] : ''));
  const CONTROL = 'button,a[href],input:not([type=hidden]),select,textarea,summary,[role=button],[role=tab],[tabindex]';
  const interactive = el => el.matches('button,a[href],input,select,textarea,summary,[role=button],[role=tab],[role=link],[role=checkbox],[role=switch]');

  function contrast(root) {
    const failures = [], unknown = []; let checked = 0; const seen = new Set();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const text = walker.currentNode, el = text.parentElement;
      if (!text.textContent.trim() || !el || seen.has(el) || !shown(el) || disabled(el)) continue;
      seen.add(el);
      const s = getComputedStyle(el);
      // Gradient-clipped text (background-clip:text, transparent fill) is painted BY its own
      // gradient: the ink is each stop, the backdrop is what lies behind the element.
      const clipped = (s.webkitBackgroundClip === 'text' || s.backgroundClip === 'text') && /gradient/.test(s.backgroundImage)
        && parse(s.webkitTextFillColor) && parse(s.webkitTextFillColor)[3] === 0;
      let w;
      if (clipped) {
        const stops = (s.backgroundImage.match(/(rgba?\([^)]*\)|color\(srgb [^)]*\))/g) || []).map(parse).filter(Boolean);
        const bgs = el.parentElement && backdrops(el.parentElement);
        w = (stops.length && bgs) ? Math.min(...stops.flatMap(st => bgs.map(b => ratio(over(st, b), b)))) : null;
      } else w = worst(parse(s.color), el);
      if (w === null) { unknown.push(where(el) + ': ' + s.color); continue; }
      checked++;
      if (w < need(s)) failures.push({where: where(el), ratio: Math.round(w*100)/100, need: need(s), text: text.textContent.trim().slice(0, 50)});
    }
    // Placeholders are text too (1.4.3); shown only while the field is empty.
    for (const el of root.querySelectorAll('input[placeholder],textarea[placeholder]')) {
      if (!el.placeholder || el.value || !shown(el) || disabled(el)) continue;
      const s = getComputedStyle(el, '::placeholder'), w = worst(parse(s.color), el);
      if (w === null) { unknown.push(where(el) + '::placeholder'); continue; }
      checked++;
      if (w < need(getComputedStyle(el))) failures.push({where: where(el) + '::placeholder', ratio: Math.round(w*100)/100, need: need(getComputedStyle(el)), text: el.placeholder.slice(0, 50)});
    }
    return {checked, failures, unknown};
  }

  function accessibleName(el) {
    const label = (el.getAttribute('aria-label') || '').trim();
    if (label) return label;
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    if (ids.length) return ids.map(id => (document.getElementById(id) || {}).textContent || '').join(' ').trim();
    if (el.labels && el.labels.length) return [...el.labels].map(l => l.textContent).join(' ').trim();
    if (el.matches('input[type=button],input[type=submit],input[type=reset]')) return (el.value || '').trim();
    const img = el.querySelector('img[alt]');
    return ((el.textContent || '').trim() || (img ? img.alt.trim() : '') || (el.getAttribute('title') || '').trim());
  }
  function names(root) {
    const bad = []; let checked = 0;
    for (const el of root.querySelectorAll(CONTROL)) {
      if (!shown(el) || !interactive(el)) continue;
      checked++;
      const name = accessibleName(el);
      const field = el.matches('input:not([type=button]):not([type=submit]):not([type=reset]),select,textarea');
      if (field && !(el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || (el.labels && el.labels.length) || el.getAttribute('title')))
        bad.push(where(el) + ': named only by placeholder or not at all');
      else if (!name) bad.push(where(el) + ': no accessible name');
      else if (!field && !/[\p{L}\p{N}]/u.test(name)) bad.push(where(el) + ': symbol-only name ' + JSON.stringify(name) + ' needs aria-label');
    }
    return {checked, bad};
  }

  // Mark the controls a keyboard user must reach. Non-interactive tabindex=-1 elements are
  // programmatic focus targets (section headings) and are not controls.
  function mark(root) {
    let n = 0; const roving = [];
    for (const el of document.querySelectorAll('[data-ax]')) delete el.dataset.ax;
    for (const el of root.querySelectorAll(CONTROL)) {
      if (!shown(el) || disabled(el) || !interactive(el)) continue;
      el.dataset.ax = String(n++);
      if (el.getAttribute('tabindex') === '-1') roving.push(el.dataset.ax);
    }
    window.__reached = new Set();
    if (!window.__axListening) {
      window.__axListening = true;
      document.addEventListener('focusin', e => { const t = e.target; if (t && t.dataset && t.dataset.ax) window.__reached.add(t.dataset.ax); }, true);
    }
    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    return {count: n, roving};
  }
  function unreached(ids) {
    return [...document.querySelectorAll('[data-ax]')].filter(el => (!ids || ids.includes(el.dataset.ax)) && !window.__reached.has(el.dataset.ax))
      .map(el => ({id: el.id, ax: el.dataset.ax, where: where(el), tabindex: el.getAttribute('tabindex'),
                   inTablist: el.getAttribute('role') === 'tab' && Boolean(el.closest('[role=tablist]'))}));
  }

  // The focused element's indicator: a visible outline or ring that contrasts 3:1 with the
  // backdrop it is drawn on (the parent's, as the ring sits around the control).
  function focusRing() {
    const el = document.activeElement;
    if (!el || el === document.body) return null;
    const s = getComputedStyle(el), width = parseFloat(s.outlineWidth) || 0;
    let ring = null;
    if (s.outlineStyle !== 'none' && width > 0) ring = parse(s.outlineColor);
    else if (s.boxShadow && s.boxShadow !== 'none') { const m = s.boxShadow.match(/(rgba?\([^)]*\)|color\(srgb [^)]*\))/); ring = m ? parse(m[1]) : null; }
    const base = el.parentElement || el;
    const w = ring ? worst(ring, base) : 0;
    return {where: where(el), ax: el.dataset ? el.dataset.ax || '' : '', ratio: w === null ? null : Math.round(w*100)/100,
            visible: Boolean(ring), outline: s.outlineStyle + ' ' + s.outlineWidth, shadow: s.boxShadow};
  }
  window.__a11y = {contrast, names, mark, unreached, focusRing};
})()
"""


def _lib(page) -> None:
    page.evaluate(LIB)


def _open_details(page, panel: str) -> int:
    # Collapsed sections hide controls from every check; open them all first.
    return page.evaluate(f"""(() => {{ let n = 0;
        for (const d of document.querySelectorAll('#{panel} details:not([open])')) {{ d.open = true; n++; }}
        return n; }})()""")


def _playing_room(**status_extra) -> Room:
    room = Room(TRACKS)
    if status_extra:
        status = room.app.status
        room.app.status = lambda: {**status(), **status_extra}
    return room


def _start(room: Room, guest: Guest) -> None:
    guest.open("queuePanel")
    guest.page.get_by_role("button", name=f"Play {shown(TRACKS[1])} now").click()
    wait_until(lambda: room.app.now_playing == TRACKS[1], "the host to start track1")
    guest.open("homePanel")
    guest.page.locator("#title").filter(has_text="track1.mp3").wait_for(timeout=8000)


def _tab_walk(page, count: int) -> list[dict]:
    rings = []
    for _ in range(count):
        page.keyboard.press("Tab")
        ring = page.evaluate("window.__a11y.focusRing()")
        if ring:
            rings.append(ring)
    return rings


def _arrow_walk(page, roving: list[str]) -> None:
    # Roving tabindex (WAI-ARIA tabs): the selected tab is the Tab stop, arrows move inside.
    first = page.locator('[role=tablist] [role=tab]:not([tabindex="-1"])')
    for i in range(first.count()):
        first.nth(i).focus()
        for _ in range(len(roving) + 2):
            page.keyboard.press("ArrowRight")


def test_get_started_card_hides_in_the_same_render_that_shows_playback():
    # The walks above start as soon as #title shows the playing track. A card that lagged
    # the status it is drawn from (a 1 s timer) was still shown then, so its links were
    # marked as controls, then vanished mid-walk under load (#3396).
    room = _playing_room()
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            page = ann.page
            ann.open("homePanel")
            page.locator("#getStarted").wait_for(state="visible", timeout=8000)
            page.evaluate("""(() => { window.__cardAtTitle = null;
              const title = document.getElementById('title');
              new MutationObserver(() => { if (window.__cardAtTitle === null && /track1/.test(title.textContent))
                window.__cardAtTitle = document.getElementById('getStarted').hidden; })
                .observe(title, {childList: true, characterData: true, subtree: true}); })()""")
            _start(room, ann)
            assert page.evaluate("window.__cardAtTitle") is True, \
                "Get started card still shown when the page first showed the playing title"
            ann.assert_clean()
    finally:
        room.close()


def test_checkers_catch_planted_failures():
    room = Room([])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            page = ann.page
            ann.open("homePanel")
            page.evaluate("""(() => {
              const box = document.createElement('div'); box.id = 'axPlant';
              box.innerHTML = '<p id="axLow" style="color:#777">low contrast words</p>'
                + '<p id="axFaded" style="opacity:.35">faded words</p>'
                + '<button id="axSymbol" type="button">✕</button>'
                + '<button id="axEmpty" type="button"></button>'
                + '<input id="axPlaceholderOnly" placeholder="Search">'
                + '<input id="axPale" aria-label="Pale" placeholder="pale hint" style="background:#fff">'
                + '<button id="axNoRing" type="button" style="outline:none;box-shadow:none">No ring</button>'
                + '<div id="axDimWrap"><button id="axDimRing" type="button">Dim ring</button></div>'
                + '<button id="axSkipped" type="button" tabindex="-1">Mouse only</button>'
                + '<div style="background:#101820"><p id="axGradOk" style="margin:0;color:#102128;background:linear-gradient(rgba(180,222,156,.92),rgba(147,201,133,.92))">dark on light gradient</p>'
                + '<p id="axGradLow" style="margin:0;color:#667;background:linear-gradient(rgba(90,100,110,.92),rgba(80,90,100,.92))">dim on dim gradient</p></div>';
              document.querySelector('#homePanel').prepend(box);
              const style = document.createElement('style');
              style.textContent = '#axPale::placeholder{color:#bbb;opacity:1}'
                + '#axNoRing:focus,#axNoRing:focus-visible{outline:none!important;box-shadow:none!important}';
              document.head.append(style);
            })()""")
            _lib(page)
            contrast = page.evaluate("window.__a11y.contrast(document.querySelector('#axPlant'))")
            assert {f["where"] for f in contrast["failures"]} >= {"axLow", "axFaded", "axPale::placeholder", "axGradLow"}, contrast
            # A gradient fill covers the page colour beneath it: readable text on it is not a failure.
            assert "axGradOk" not in {f["where"] for f in contrast["failures"]}, contrast
            names = page.evaluate("window.__a11y.names(document.querySelector('#axPlant'))")
            flagged = " ".join(names["bad"])
            for ident in ("axSymbol", "axEmpty", "axPlaceholderOnly"):
                assert ident in flagged, names
            assert "axNoRing" not in flagged and "axDimRing" not in flagged
            marked = page.evaluate("window.__a11y.mark(document.querySelector('#axPlant'))")
            # The walk may start past the plants and wrap round the whole page to reach them.
            stops = page.evaluate("document.querySelectorAll('a[href],button,input,select,textarea,"
                                  "summary,audio,video,[tabindex]').length")
            _tab_walk(page, stops + marked["count"])
            missed = page.evaluate("window.__a11y.unreached()")
            assert [m["id"] for m in missed if not m["inTablist"]] == ["axSkipped"], missed
            page.locator("#axNoRing").focus()
            ring = page.evaluate("window.__a11y.focusRing()")
            assert ring["visible"] is False, ring
            # A ring the same colour as the surface behind it is drawn but invisible.
            page.locator("#axDimRing").focus()
            page.evaluate("document.getElementById('axDimWrap').style.background ="
                          " getComputedStyle(document.getElementById('axDimRing')).outlineColor")
            ring = page.evaluate("window.__a11y.focusRing()")
            assert ring["visible"] and ring["ratio"] < 3, ring
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_every_room_control_is_reachable_named_and_shows_focus(scheme):
    room = _playing_room()
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            page = ann.page
            page.emulate_media(color_scheme=scheme)
            _start(room, ann)
            _lib(page)
            problems: list[str] = []
            exempt_used: set[str] = set()
            for panel in PANELS:
                ann.open(panel)
                _open_details(page, panel)
                page.evaluate(SETTLED)
                names = page.evaluate(f"window.__a11y.names(document.querySelector('#{panel}'))")
                assert names["checked"] > 0, f"{panel}: no controls found to check"
                problems += [f"{panel} name: {bad}" for bad in names["bad"]]

                marked = page.evaluate(f"window.__a11y.mark(document.querySelector('#{panel}'))")
                assert marked["count"] > 0, f"{panel}: no controls marked"
                rings = _tab_walk(page, marked["count"] + 80)
                if marked["roving"]:
                    _arrow_walk(page, marked["roving"])
                for ring in rings:
                    if not ring["ax"]:
                        continue  # outside this panel (app bar, nav); checked with its own panel
                    if not ring["visible"]:
                        problems.append(f"{panel} focus: {ring['where']} has no visible focus indicator")
                    elif ring["ratio"] is not None and ring["ratio"] < 3:
                        problems.append(f"{panel} focus: {ring['where']} ring contrast {ring['ratio']} < 3")
                for miss in page.evaluate("window.__a11y.unreached()"):
                    if miss["id"] in REACH_EXEMPT:
                        exempt_used.add(miss["id"])
                        continue
                    how = "arrow keys inside its tablist" if miss["inTablist"] else "Tab"
                    problems.append(f"{panel} keyboard: {miss['where']} (tabindex={miss['tabindex']}) not reachable by {how}")
            assert not problems, "\n".join(problems)
            assert exempt_used == set(REACH_EXEMPT), f"stale REACH_EXEMPT: {set(REACH_EXEMPT) - exempt_used}"
            ann.assert_clean()
    finally:
        room.close()


class _Provider:
    """Read-only magnet discovery, so Find results render populated rows and groups."""

    kinds = frozenset({"magnet"})
    tools = {"magnet": "fixture"}
    probe = launcher = None

    def search_available(self) -> bool:
        return False

    def magnet_search_available(self) -> bool:
        return True

    def search_magnets(self, value, cancelled, on_source=None) -> list[dict]:
        rows = [("film", 40), ("show", None), ("music", 0), ("book", 3)]
        return [{"id": f"{n + 1:040x}", "title": f"Sherlock Holmes {kind}", "kind": kind,
                 "source": "Fixture catalogue", "seeders": seeds,
                 "seeders_observed_at": 1_796_000_000 if seeds is not None else None,
                 "seed_provenance": "observed" if seeds is not None else "unknown"}
                for n, (kind, seeds) in enumerate(rows)]


def _contrast(page, root: str, where: str, problems: list[str], used: set[str]) -> int:
    result = page.evaluate(f"window.__a11y.contrast(document.querySelector({root!r}))")
    assert not result["unknown"], f"{where}: backdrop not measurable for {result['unknown']}"
    for failure in result["failures"]:
        if failure["where"] in CONTRAST_EXEMPT:
            used.add(failure["where"])
            continue
        problems.append(f"{where}: {failure}")
    return result["checked"]


@pytest.mark.parametrize("scheme", ["dark", "light"])
@pytest.mark.parametrize("viewport", [(390, 844), (1280, 900)], ids=["phone", "desktop"])
def test_room_text_meets_aa_contrast_in_every_section_and_state(scheme, viewport):
    room = _playing_room()
    room.server.link_readiness_provider = _Provider()
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            problems: list[str] = []
            used: set[str] = set()
            # Before joining: the name form is the first thing every guest reads.
            context = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]},
                                          service_workers="block", color_scheme=scheme)
            first = context.new_page()
            first.goto(room.origin + "/", wait_until="domcontentloaded")
            first.locator("#name").wait_for()
            first.locator("#scBoot").wait_for(state="hidden")  # measure after the splash fades out
            _lib(first)
            assert _contrast(first, "body", "join form", problems, used) > 0
            # The loading splash itself, fully shown (it is mid-fade at any later moment).
            first.evaluate("(() => { const s = document.getElementById('scBoot');"
                           " s.classList.remove('sc-boot-fade'); s.hidden = false; })()")
            assert _contrast(first, "#scBoot", "loading splash", problems, used) > 0
            context.close()

            ann = Guest(browser, room, "Ann", viewport)
            page = ann.page
            page.emulate_media(color_scheme=scheme)
            _start(room, ann)
            _lib(page)
            for panel in PANELS:
                ann.open(panel)
                _open_details(page, panel)
                page.evaluate(SETTLED)
                checked = _contrast(page, "body", f"{scheme} {viewport} {panel}", problems, used)
                assert checked > 5, f"{panel}: only {checked} text runs measured"
                if panel == "mediaPanel":
                    # A selected count must keep the selected text/background
                    # contrast, not lose it to a foreground-colour tint.
                    for kind in ("Music", "Pictures", "Other", "Video"):
                        tab = page.locator(f"#mediaTab{kind}")
                        tab.click()
                        assert tab.get_attribute("aria-selected") == "true"
                        assert _contrast(page, f"#mediaTab{kind}",
                                         f"{scheme} {viewport} selected {kind}", problems, used) >= 2

            # Populated and pressed states: Find groups with seed text, a pressed chip, status text.
            ann.open("findPanel")
            page.locator("#findInput").fill("sh")
            page.locator("#magnetSearch").click()
            page.locator("#magnetSearchStatus").filter(has_text="at least three").wait_for(timeout=8000)
            _contrast(page, "#findPanel", f"{scheme} {viewport} find status", problems, used)
            page.locator("#findInput").fill("sherlock homes")
            page.locator("#magnetSearch").click()
            page.locator("#magnetSearchStatus").filter(has_text="catalogue results").wait_for(timeout=8000)
            page.locator("#findChips button[data-kind='film']").click()
            assert page.locator("#findChips button[aria-pressed='true']").count() == 1
            _contrast(page, "#findPanel", f"{scheme} {viewport} find results", problems, used)

            # The current-section nav link (aria-current) is styled differently; measure it too.
            ann.open("queuePanel")
            assert page.locator("nav a[aria-current='page']").count() >= 1
            _contrast(page, "nav", f"{scheme} {viewport} nav current", problems, used)

            assert not problems, "\n".join(problems)
            assert used == set(CONTRAST_EXEMPT), f"stale CONTRAST_EXEMPT: {set(CONTRAST_EXEMPT) - used}"
            ann.assert_clean()
    finally:
        room.close()


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_room_dialogs_take_focus_meet_contrast_and_return_focus_on_escape(scheme):
    room = _playing_room(can_adjust_picture=True)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            page = ann.page
            page.emulate_media(color_scheme=scheme)
            _start(room, ann)
            _lib(page)
            problems: list[str] = []
            used: set[str] = set()
            page.locator("#npFine > summary").click()
            openers = {"subtitlesOpen": "subtitlesDialog", "pictureOpen": "pictureDialog"}
            for opener, dialog in openers.items():
                button = page.locator(f"#{opener}")
                wait_until(button.is_enabled, f"{opener} to be enabled", pump=page)
                button.click()
                page.locator(f"#{dialog}[open]").wait_for(timeout=8000)
                state = page.evaluate(f"""(() => {{ const d = document.getElementById({dialog!r});
                    return {{labelled: Boolean(d.getAttribute('aria-labelledby') || d.getAttribute('aria-label')),
                             focusInside: d.contains(document.activeElement)}}; }})()""")
                assert state == {"labelled": True, "focusInside": True}, f"{dialog}: {state}"
                checked = _contrast(page, f"#{dialog}", f"{scheme} {dialog}", problems, used)
                assert checked > 0, f"{dialog}: no text measured"
                names = page.evaluate(f"window.__a11y.names(document.getElementById({dialog!r}))")
                problems += [f"{dialog} name: {bad}" for bad in names["bad"]]
                page.keyboard.press("Escape")
                page.locator(f"#{dialog}[open]").wait_for(state="detached", timeout=8000)
                assert page.evaluate("document.activeElement.id") == opener, \
                    f"{dialog}: Escape must return focus to {opener}"

            # Keyboard shortcuts help opens from the keyboard ("?") and closes with Escape.
            page.evaluate("document.activeElement && document.activeElement.blur()")
            page.keyboard.press("?")
            page.locator("#shortcutsHelp[open]").wait_for(timeout=8000)
            assert page.evaluate("document.getElementById('shortcutsHelp').contains(document.activeElement)")
            _contrast(page, "#shortcutsHelp", f"{scheme} shortcutsHelp", problems, used)
            page.keyboard.press("Escape")
            page.locator("#shortcutsHelp[open]").wait_for(state="detached", timeout=8000)

            assert not problems, "\n".join(problems)
            ann.assert_clean()
    finally:
        room.close()


def test_live_desktop_uses_workspace_and_keeps_title_compact():
    room = Room([])
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1760, 900))
            guest.open("homePanel")
            page = guest.page
            main_width = page.locator("main").bounding_box()["width"]
            assert main_width >= 0.90 * 1760
            assert page.locator("#title").evaluate(
                "el => parseFloat(getComputedStyle(el).fontSize)") <= 24
            guest.open("queuePanel")
            # Owner now requires every pane to occupy the same workspace.
            assert abs(page.locator("main").bounding_box()["width"] - main_width) <= 2
            # The nav rail (88px) and gutters take part of the row; the pane still fills the rest.
            assert page.locator("#queuePanel").bounding_box()["width"] >= 0.85 * 1760
            guest.assert_clean()
    finally:
        room.close()
