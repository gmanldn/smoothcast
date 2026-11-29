"""Fast headless contracts for the full running-build identity (#623)."""
from __future__ import annotations

import ast
from html.parser import HTMLParser
from pathlib import Path

import portal
import portal_screen_page
import version


IDENTITY = "v4.5.6 - 2026-11-28 1234 - Agile-Badger"


class _VersionBadge(HTMLParser):
    def __init__(self):
        super().__init__()
        self.attrs: dict[str, str] | None = None
        self.text = ""
        self._reading = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "span" and values.get("id") == "scVersion":
            self.attrs = values
            self._reading = True

    def handle_endtag(self, tag):
        if tag == "span" and self._reading:
            self._reading = False

    def handle_data(self, data):
        if self._reading:
            self.text += data


def test_both_web_interfaces_render_the_complete_release_identity(monkeypatch):
    monkeypatch.setattr(version, "identity_label", lambda: IDENTITY)

    pages = (portal._page().decode(), portal_screen_page.screen_page().decode())
    for markup in pages:
        badge = _VersionBadge()
        badge.feed(markup)
        assert badge.text == IDENTITY
        assert badge.attrs["aria-label"] == f"Host version {IDENTITY}"
        assert "__SC_VERSION__" not in markup

    room_css = portal._HTML[portal._HTML.index(".sc-version{"):
                            portal._HTML.index("}", portal._HTML.index(".sc-version{"))]
    screen_css = portal_screen_page._SCREEN_HTML[
        portal_screen_page._SCREEN_HTML.index(".screen-version{"):
        portal_screen_page._SCREEN_HTML.index(
            "}", portal_screen_page._SCREEN_HTML.index(".screen-version{"))]
    assert "white-space:normal" in room_css
    assert "white-space:normal" in screen_css


def test_gtk_header_uses_full_identity_and_wraps_instead_of_truncating():
    source = (Path(__file__).resolve().parents[1] / "src" / "panel_ui.py").read_text()
    tree = ast.parse(source)
    panel = next(node for node in tree.body
                 if isinstance(node, ast.ClassDef) and node.name == "PanelMixin")
    build_ui = next(node for node in panel.body
                    if isinstance(node, ast.FunctionDef) and node.name == "_build_ui")
    calls = [node for node in ast.walk(build_ui) if isinstance(node, ast.Call)]

    def is_method(call: ast.Call, name: str) -> bool:
        return isinstance(call.func, ast.Attribute) and call.func.attr == name

    label_call = next(call for call in calls if is_method(call, "Label"))
    assert any(isinstance(arg, ast.Call)
               and isinstance(arg.func, ast.Attribute)
               and arg.func.attr == "identity_label"
               for keyword in label_call.keywords for arg in [keyword.value])
    badge_calls = [call for call in calls
                   if isinstance(call.func, ast.Attribute)
                   and isinstance(call.func.value, ast.Name)
                   and call.func.value.id == "identity_badge"]
    assert any(is_method(call, "set_wrap") and len(call.args) == 1
               and isinstance(call.args[0], ast.Constant) and call.args[0].value is True
               for call in badge_calls)
    assert any(is_method(call, "set_tooltip_text")
               and any(isinstance(arg, ast.Call)
                       and isinstance(arg.func, ast.Attribute)
                       and arg.func.attr == "identity_label" for arg in call.args)
               for call in badge_calls)
    assert not any(is_method(call, "set_ellipsize") for call in badge_calls)
