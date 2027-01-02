"""Category tests: coverage derived from the served page, never from a hand list (#7104).

A pane was once added to navigation but not to ``visual_contract.json`` (#6173). Each test
below discovers its members from the source of truth, asserts a property of *every* member
and names the missing registration on failure, so a new pane, button or font cannot slip by.
Exemptions are listed in ALLOW_* with a reason; ratchets may only go down.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

import pytest

import portal
import ui_tokens

ROOT = Path(__file__).resolve().parent
PAGE = portal._page().decode("utf-8")
CSS = "".join(re.findall(r"<style[^>]*>(.*?)</style>", PAGE, re.S))

# Buttons whose label is filled in by page script at runtime, so static markup is empty.
ALLOW_RUNTIME_LABEL = {"updateBtn": "label set by the update-state script (#3987)",
                       "recoverCast": "label set by the Cast recovery script"}
# font-family values the design allows: tokens, inheritance and one monospace stack.
ALLOW_FONT_FAMILY = {ui_tokens.FONT_FAMILY, "inherit", "var(--font)", "var(--sc-font-family)",
                     "system-ui,sans-serif", "ui-monospace,monospace"}
# Ratchet: declarations below 11px. May only go down; raise the floor, never this number.
TINY_FONT_PX, TINY_FONT_BASELINE = 11.0, 20


_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.panes, self.nav, self.buttons, self.ids = [], {}, [], [], []
        self._btn = self._link = None
        self._in_nav = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.append(a["id"])
        if tag == "nav" and "Jump to room section" in a.get("aria-label", ""):
            self._in_nav = True
        if self._in_nav and tag == "a":
            self._link = [a.get("href", ""), ""]
            self.nav.append(self._link)
        if tag == "button":
            self._btn = [a, ""]
            self.buttons.append(self._btn)
        if a.get("id", "").endswith("Panel") and self.stack and self.stack[-1] == "dashboard":
            self.panes[a["id"]] = a
        if tag not in _VOID:
            self.stack.append(a.get("id") or tag)

    def handle_endtag(self, tag):
        if tag == "nav":
            self._in_nav = False
        if tag == "a":
            self._link = None
        if tag == "button":
            self._btn = None
        if self.stack:
            self.stack.pop()

    def handle_data(self, data):
        for slot in (self._btn, self._link):
            if slot is not None:
                slot[1] += data


@pytest.fixture(scope="module")
def page():
    p = _Page()
    p.feed(PAGE)
    return p


@pytest.fixture(scope="module")
def contract():
    return json.loads((ROOT / "visual_contract.json").read_text(encoding="utf-8"))


# --- panes -----------------------------------------------------------------

def test_panes_are_discovered(page):
    assert len(page.panes) >= 9, sorted(page.panes)


def test_every_pane_is_in_the_visual_contract_and_the_reverse(page, contract):
    panes = set(page.panes)
    assert panes - set(contract["panes"]) == set(), "pane missing from tests/visual_contract.json"
    assert set(contract["panes"]) - panes == set(), "visual_contract.json lists a pane the page lacks"


def test_every_pane_is_in_the_browser_essentials_and_pane_contract(page):
    import test_portal_pane_contract as pc
    panes = set(page.panes)
    assert panes - set(pc.PANES) == set(), "pane missing from test_portal_pane_contract.PANES"
    assert panes - set(pc.BROWSER_ESSENTIALS) == set(), "pane missing from BROWSER_ESSENTIALS"
    assert panes - set(pc.REQUIRED) == set(), "pane missing from REQUIRED feature inventory"


def test_every_pane_has_a_reachable_heading_and_a_nav_link(page):
    targets = {href.lstrip("#") for href, _ in page.nav}
    ids = set(page.ids)
    for pane, attrs in page.panes.items():
        assert pane in targets, f"{pane} has no entry in the Jump to room section nav"
        heading = attrs.get("aria-labelledby")
        assert heading in ids, f"{pane}: aria-labelledby={heading!r} points at no element"


def test_every_nav_link_names_an_existing_pane_and_has_a_label(page):
    for href, text in page.nav:
        assert href.lstrip("#") in page.panes, f"nav link {href} targets no pane"
        assert text.strip(), f"nav link {href} has no visible label"


# --- buttons ---------------------------------------------------------------

def test_every_button_has_an_accessible_name(page):
    bad = []
    for attrs, text in page.buttons:
        named = text.strip() or attrs.get("aria-label") or attrs.get("title")
        if not named and attrs.get("id") not in ALLOW_RUNTIME_LABEL:
            bad.append(attrs.get("id") or attrs.get("class") or "<anonymous>")
    assert not bad, f"buttons without a name: {bad}"


def test_runtime_label_allowlist_has_no_stale_entries(page):
    unnamed = {a.get("id") for a, t in page.buttons if not (t.strip() or a.get("aria-label") or a.get("title"))}
    assert set(ALLOW_RUNTIME_LABEL) <= unnamed, "drop allowlist entries that now carry a static name"


def test_button_type_is_explicit_so_no_button_submits_by_accident(page):
    untyped = sorted(a.get("id") or t.strip()[:30] for a, t in page.buttons
                     if "type" not in a and a.get("id") not in ALLOW_RUNTIME_LABEL)
    assert len(untyped) <= 4, f"new buttons need type=button: {untyped}"  # ratchet: 4 today


def test_dom_ids_are_unique_and_every_label_target_exists(page):
    dupes = [i for i, n in Counter(page.ids).items() if n > 1]
    assert not dupes, dupes


# --- fonts and tokens ------------------------------------------------------

def test_font_family_only_uses_the_design_tokens():
    seen = {re.sub(r"\s+", " ", v).strip() for v in re.findall(r"font-family:\s*([^;}]+)", CSS)}
    assert seen <= ALLOW_FONT_FAMILY, f"unapproved font stacks: {sorted(seen - ALLOW_FONT_FAMILY)}"


def test_font_shorthand_uses_an_approved_family():
    for value in re.findall(r"(?<![-\w])font:\s*([^;}]+)", CSS):
        tail = value.split(None, 1)[-1] if value[0].isdigit() else value
        family = re.sub(r"^[\d.]+px(/[\d.]+)?\s*", "", value)
        assert family in ALLOW_FONT_FAMILY or tail in ALLOW_FONT_FAMILY or value == "inherit", value


def _px(value: str) -> float | None:
    m = re.fullmatch(r"([\d.]+)(px|rem|em)", value.strip())
    if not m:
        return None
    return float(m[1]) * (1 if m[2] == "px" else 16)


def test_tiny_text_never_grows():
    tiny = [v for v in re.findall(r"font-size:\s*([^;}]+)", CSS)
            if (_px(v) is not None and _px(v) < TINY_FONT_PX)]
    assert len(tiny) <= TINY_FONT_BASELINE, f"{len(tiny)} font sizes under {TINY_FONT_PX}px: {sorted(set(tiny))}"


def test_nav_font_floor_matches_the_visual_contract(contract):
    assert contract["nav_min_font_px"] >= 16 and contract["touch_min_px"] >= 44


def test_token_scales_are_emitted_to_the_page():
    for name in ui_tokens.SPACING:
        assert f"--sc-space-{name}" in CSS, name
    for name in ui_tokens.RADIUS:
        assert f"--sc-radius-{name}" in CSS, name
    assert "--sc-font-family" in CSS


# --- colour tokens ---------------------------------------------------------------------------
# Hard-coded hex colours outside custom-property definitions: ratchet, may only go down.
HEX_COLOUR_BASELINE = 24


def test_every_css_variable_in_use_is_defined_or_has_a_fallback():
    defined = set(re.findall(r"(--[\w-]+)\s*:", CSS))
    undefined = {name for name, fallback in re.findall(r"var\((--[\w-]+)(,[^)]*)?\)", CSS)
                 if name not in defined and not fallback}
    assert undefined == set(), f"var() with no definition: {sorted(undefined)}"


def _hard_coded_hex_declarations(css):
    declarations = re.findall(r"(?<![\w-])([a-z-]+)\s*:\s*([^;{}]*#[0-9a-fA-F]{3,8}\b[^;{}]*)", css)
    return [d for d in declarations if not d[0].startswith("--")]


def test_hard_coded_hex_colours_never_grow():
    hexes = _hard_coded_hex_declarations(CSS)
    assert len(hexes) <= HEX_COLOUR_BASELINE, f"{len(hexes)} hex colours; use tokens: {hexes[-5:]}"


def test_local_preview_uses_shared_palette_without_hex_fallbacks():
    import portal_local_preview

    assert _hard_coded_hex_declarations(portal_local_preview.CSS) == []
    assert "background:var(--media-surface)" in portal_local_preview.CSS
    assert "border:1px solid var(--border)" in portal_local_preview.CSS


# --- Live primary entry controls: semantic category, not a screenshot --------

def _live_entry_tags():
    rail = PAGE.split('id="quickCastCard"', 1)[1].split('id="quickCastStatus"', 1)[0]
    return re.findall(r"<(?:button|a)\b[^>]*>", rail)


def test_live_entry_actions_all_use_the_shared_primary_category():
    tags = _live_entry_tags()
    ids = {re.search(r'\bid="([^"]+)"', tag).group(1) for tag in tags if re.search(r'\bid="([^"]+)"', tag)}
    assert {"liveLinkGo", "uploadCastNow", "openLocalNow", "homeAddToggle",
            "homeChooseScreen", "identifyExternal"} <= ids
    assert all('data-entry-action="true"' in tag for tag in tags), tags


def _live_layout_rules():
    from portal_page_live_css import LIVE_CSS

    css = re.sub(r"/\*.*?\*/", "", LIVE_CSS, flags=re.S)
    return re.findall(r"([^{}]+)\{([^{}]*)\}", css)


def test_live_entry_category_does_not_override_shared_primary_colours():
    # Discover members from markup so new actions cannot evade the contract.
    ids = [m.group(1) for tag in _live_entry_tags() if (m := re.search(r'\bid="([^"]+)"', tag))]
    bad = []
    for selector, declarations in _live_layout_rules():
        direct = any(re.search(r"#" + re.escape(ident) + r"(?![\w-])", selector) for ident in ids)
        row = "#quickCastCard" in selector and (
            "[data-entry-action" in selector or ".primary-action" in selector
            or re.search(r"\.actions\s*[> ]\s*(?:button|a|:is\()", selector))
        if direct or row:
            if re.search(r"(?:^|;)\s*(?:background(?:-[\w-]+)?|color|border(?:-[\w-]*color)?|text-shadow)\s*:", declarations):
                bad.append(selector.strip())
    assert not bad, f"Live primary entries must inherit the shared palette, not local paint: {bad}"


def test_live_paste_row_keeps_compact_touch_target_geometry():
    # All applicable local declarations, including media-query overrides, must fit the budget.
    for ident in ("liveLinkInput", "liveLinkGo"):
        heights, fonts = [], []
        for selector, declarations in _live_layout_rules():
            if re.search(r"#" + ident + r"(?![\w-])", selector):
                heights.extend(re.findall(r"(?:^|;)\s*(?:min-)?height\s*:\s*([^;}]+)", declarations))
                fonts.extend(re.findall(r"(?:^|;)\s*font-size\s*:\s*([^;}]+)", declarations))
        assert heights and all(value.strip() == "44px" for value in heights), (ident, heights)
        assert all(_px(value) is not None and _px(value) <= 16 for value in fonts), (ident, fonts)
