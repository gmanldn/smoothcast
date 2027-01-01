"""Accessible-name ratchet for the served web room page (#2007, #2094).

``test_a11y_inventory.py`` walks GTK widgets; the web page that replaces them had no
equivalent. Static analysis of the served HTML: every control needs a name, ids are unique,
and every ``aria-labelledby``/``aria-describedby``/``for`` target exists. A control whose
name is filled in by script after load is listed in ``NAMED_BY_SCRIPT`` with the reason; the
list may only shrink (a stale entry fails).
"""
from __future__ import annotations

import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal  # noqa: E402

# Hidden until the page has something to say; the script sets the text before showing them.
NAMED_BY_SCRIPT = {"updateBtn", "recoverCast"}
CONTROLS = {"button", "input", "select", "textarea", "summary", "a"}


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.controls: list[dict] = []
        self.stack: list[dict] = []
        self.ids: list[str] = []
        self.for_targets: set[str] = set()
        self.refs: list[tuple[str, str]] = []
        self.labels: list[dict] = []
        self.html_lang = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.html_lang = a.get("lang", "")
        if "id" in a:
            self.ids.append(a["id"])
        for key in ("aria-labelledby", "aria-describedby"):
            for ref in (a.get(key) or "").split():
                self.refs.append((a.get("id", tag), ref))
        if tag == "label":
            if a.get("for"):
                self.for_targets.add(a["for"])
            self.stack.append({"t": "label", "a": a, "text": "", "wrap": True})
        if tag in CONTROLS and not (tag == "input" and a.get("type") == "hidden") \
                and not ("hidden" in a and a.get("aria-hidden") == "true") \
                and not (tag == "a" and "href" not in a):
            control = {"t": tag, "a": a, "text": "", "in_label": any(s["t"] == "label" for s in self.stack)}
            self.controls.append(control)
            if tag != "input":  # it has no end tag: kept open, it would keep the label around it open too
                self.stack.append(control)
        if tag == "img" and "alt" not in a and a.get("role") != "presentation":
            self.controls.append({"t": "img", "a": a, "text": "", "in_label": False})

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1]["t"] == tag:
            self.stack.pop()

    def handle_data(self, data):
        for item in self.stack:
            item["text"] += data


def _page() -> _Page:
    parsed = _Page()
    parsed.feed(portal._page().decode("utf-8"))
    return parsed


def _named(control: dict, parsed: _Page) -> bool:
    a = control["a"]
    if control["t"] == "img":
        return False
    if control["text"].strip() or a.get("aria-label") or a.get("aria-labelledby") or a.get("title"):
        return True
    if a.get("id") in parsed.for_targets or control["in_label"]:
        return True
    return control["t"] == "input" and a.get("type") in ("button", "submit") and bool(a.get("value"))


def test_every_control_in_the_served_page_has_an_accessible_name():
    parsed = _page()
    unnamed = {c["a"].get("id") or f"<{c['t']} {c['a']}>" for c in parsed.controls if not _named(c, parsed)}
    assert unnamed <= NAMED_BY_SCRIPT, f"unnamed controls: {sorted(unnamed - NAMED_BY_SCRIPT)}"
    assert NAMED_BY_SCRIPT <= unnamed, f"stale allow-list entries: {sorted(NAMED_BY_SCRIPT - unnamed)}"


def test_ids_are_unique_and_every_label_and_description_target_exists():
    parsed = _page()
    duplicates = sorted({i for i in parsed.ids if parsed.ids.count(i) > 1})
    assert not duplicates, duplicates
    known = set(parsed.ids)
    missing = sorted((who, ref) for who, ref in parsed.refs if ref not in known)
    assert not missing, missing
    assert not sorted(parsed.for_targets - known), sorted(parsed.for_targets - known)


def test_page_declares_a_language():
    assert _page().html_lang


def test_a_box_inside_a_label_does_not_name_what_follows():
    parsed = _Page()
    parsed.feed('<label><input type="checkbox" id="box">On</label><button id="bare"></button>'
                '<input id="picker" type="file" hidden aria-hidden="true"><input id="lone">')
    assert [c["a"]["id"] for c in parsed.controls if not _named(c, parsed)] == ["bare", "lone"]
