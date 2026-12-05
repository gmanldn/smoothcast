"""Live (Home) quick-action links collapse behind one compact, accessible Add control."""
from __future__ import annotations

import re
from html.parser import HTMLParser

import portal
import portal_page_css
import portal_page_js

ACTIONS = ("homeUpload", "homeYoutube", "homeMagnet", "homeFind")


class _Dom(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict]] = []
        self.attrs: dict[str, dict] = {}
        self.ancestors: dict[str, list[str]] = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.attrs[a["id"]] = a
            self.ancestors[a["id"]] = [t[1]["id"] for t in self.stack if "id" in t[1]]
        if tag not in {"meta", "link", "input", "img", "br", "hr", "source", "path"}:
            self.stack.append((tag, a))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def _dom():
    d = _Dom()
    d.feed(portal._page().decode("utf-8"))
    return d


def test_add_is_a_closed_by_default_disclosure_button():
    toggle = _dom().attrs["homeAddToggle"]
    assert toggle["type"] == "button"
    assert toggle["aria-expanded"] == "false"
    assert toggle["aria-controls"] == "homeActions"
    group = _dom().attrs["homeActions"]
    assert "hidden" in group and group["role"] == "group"


def test_four_actions_stay_in_the_dom_inside_the_collapsed_group_and_home():
    dom = _dom()
    for action in ACTIONS:
        assert "homeActions" in dom.ancestors[action], action
        assert "homePanel" in dom.ancestors[action], action
    assert "homePanel" in dom.ancestors["homeAddToggle"]
    assert dom.attrs["homeUpload"]["href"] == "#uploadCard"
    assert dom.attrs["homeFind"]["href"] == "#findPanel"
    assert dom.attrs["homeYoutube"]["data-home-link"] == "youtube"
    assert dom.attrs["homeMagnet"]["data-home-link"] == "magnet"


def test_live_holds_no_queue_list():
    dom = _dom()
    assert "homePanel" not in dom.ancestors["queue"]
    assert "homePanel" not in dom.ancestors["queuePanel"]


def test_js_toggles_aria_expanded_closes_on_escape_and_restores_focus():
    js = portal_page_js.__dict__
    text = "".join(v for v in js.values() if isinstance(v, str))
    block = text[text.index('$("homeAddToggle")'):]
    block = block[:block.index("})();")]
    assert 'setAttribute("aria-expanded"' in block
    assert 'event.key==="Escape"' in block
    assert "toggle.focus(" in block and ".home-action" in block and "first.focus(" in block


def test_closed_state_adds_no_height():
    css = portal_page_css.__dict__
    text = "".join(v for v in css.values() if isinstance(v, str))
    assert "#homePanel .home-actions[hidden]{display:none}" in text
