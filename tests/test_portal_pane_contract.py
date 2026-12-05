"""Per-pane structure contract for the served web page (#3983, Refs #3254 #3963).

A stray closing tag in Live once closed #dashboard early, so the CSS that hides inactive
panes (``#dashboard[data-room-blade=X] > :not(X)``) stopped matching and every pane
rendered stacked, with Live very long. These checks need no browser.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

import portal
import portal_page_css

PANES = ("homePanel", "queuePanel", "findPanel", "mediaPanel", "meshPanel",
         "screensPanel", "peoplePanel", "advancedPanel")
TRACKED = {"div", "section", "details", "dialog", "nav", "main", "figure", "ul", "ol", "form", "dl", "select"}


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.parent, self.problems = [], {}, []

    def handle_starttag(self, tag, attrs):
        if tag not in TRACKED:
            return
        ident = dict(attrs).get("id")
        if ident:
            self.parent[ident] = self.stack[-1][1] if self.stack else None
        self.stack.append((tag, ident))

    def handle_endtag(self, tag):
        if tag not in TRACKED:
            return
        if not self.stack or self.stack[-1][0] != tag:
            self.problems.append(f"unbalanced </{tag}> inside {self.stack[-1] if self.stack else None}")
            return
        self.stack.pop()


def _tree() -> _Tree:
    tree = _Tree()
    tree.feed(portal._page().decode("utf-8"))
    return tree


def test_markup_is_balanced_so_browsers_nest_panes_as_written():
    tree = _tree()
    assert tree.problems == []
    assert tree.stack == []


def test_every_pane_is_a_direct_child_of_dashboard():
    tree = _tree()
    for pane in PANES:
        assert pane in tree.parent, f"{pane} is missing from the page"
        assert tree.parent[pane] == "dashboard", f"{pane} sits inside {tree.parent[pane]}, not #dashboard"


def test_live_contents_stay_inside_live_and_queue_contents_inside_queue():
    tree = _tree()
    for inner in ("playback", "livePoster", "quickCastCard"):
        assert tree.parent[inner] != "dashboard", f"{inner} escaped Live"
    assert tree.parent["queue"] == "queuePanel"


def test_nav_has_one_link_per_pane_in_owner_order():
    page = portal._page().decode("utf-8")
    nav = re.search(r"<nav aria-label=\"Jump to room section\">(.*?)</nav>", page, re.S).group(1)
    hrefs = re.findall(r'href="#(\w+)"', nav)
    assert sorted(hrefs) == sorted(PANES)
    assert hrefs[:4] == ["homePanel", "queuePanel", "peoplePanel", "findPanel"]
    assert hrefs[-1] == "advancedPanel"


def test_css_shows_exactly_one_pane_per_route_and_home_by_default():
    css = portal_page_css.CSS
    for pane in PANES:
        assert f'#dashboard[data-room-blade="{pane}"]>:not(nav):not(#errorDash):not(#{pane})' in css
    assert "#dashboard:not([data-room-blade])>:not(nav):not(#errorDash):not(#homePanel){display:none}" in css


def test_live_preview_height_is_bounded_and_collapses_without_artwork():
    css = portal_page_css.CSS
    assert "#playback .np-overview #livePoster,#playback .np-overview #nowArt{max-height:150px" in css
    assert "#playback .np-overview:not(:has(#livePoster:not([hidden]),#nowArt:not([hidden])))" in css


def test_live_preview_and_transport_precede_secondary_cards():
    page = portal._page().decode("utf-8")
    home = page[page.index('id="homePanel"'):page.index('id="queuePanel"')]
    order = [home.index(x) for x in ('id="livePoster"', 'class="actions np-transport"', 'id="quickCastCard"')]
    assert order == sorted(order)
    assert 'id="queue"' not in home and 'id="selectVisibleQueue"' not in home
