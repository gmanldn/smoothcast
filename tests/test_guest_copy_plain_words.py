"""Guest-facing copy built in script or on the server says "TV or speaker", not "receiver" (#599).

The static-HTML guard in test_portal_guest_ux.py cannot see strings that are
built in the page script or returned by the server (reply text, 409 reasons,
cast feedback).  This is a source-level guard over those strings, so it is
tight to layout by design; each allowlist entry carries the reason it is not
guest-first copy.
"""
from __future__ import annotations

import ast
import pathlib
import re

import portal_page_js
import portal_page_upload_js

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
JARGON = re.compile(r"\breceivers?\b", re.IGNORECASE)

# Server modules whose string literals reach guests as reply text, 409 reasons or cast feedback.
SERVER_MODULES = ("cast_path.py", "portal_host_ops.py", "portal_cast_upload.py",
                  "portal_commands.py", "cast_portal_queue.py", "headless_portal_ops.py",
                  "headless_portal_youtube.py")

# Script literals that may keep the word, with the reason.
SCRIPT_ALLOWED = {
    # The Network activity panel is the exempt technical view of every receiver on the LAN
    # (test_guest_visible_text_uses_plain_words exempts #networkActivity for the same reason).
    "Unknown receiver": "network activity panel row",
    "Receiver": "network activity panel protocol fallback",
    "reachable receivers": "network activity panel summary",
    "Unreachable receivers are omitted": "network activity panel empty note",
    # The Technical details transfer log (#transferTech) is exempt in the static guard.
    "receiver confirmation is separate": "technical transfer event log",
}


def _docstring_nodes(tree):
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                skip.add(id(body[0].value))
    return skip


def server_literals(name):
    tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
    skip = _docstring_nodes(tree)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in skip and " " in node.value):
            yield node.value


def test_server_strings_that_reach_guests_avoid_receiver_jargon():
    found = [(name, text) for name in SERVER_MODULES for text in server_literals(name)
             if JARGON.search(text)]
    assert not found, f"guest-visible server copy says receiver: {found}"


def script_literals(js):
    for match in re.finditer(r'"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`', js):
        yield match.group(1) if match.group(1) is not None else match.group(2)


def test_script_strings_avoid_receiver_jargon_outside_allowlist():
    found = []
    for module in (portal_page_js, portal_page_upload_js):
        for text in script_literals(module.JS):
            if " " in text and JARGON.search(text) and not any(k in text for k in SCRIPT_ALLOWED):
                found.append(text)
    # Property names such as `.receiver` and `receiver:` are code, not copy, and have no space.
    assert not found, f"guest-visible script copy says receiver: {found}"


def test_guest_transfer_room_status_uses_plain_speaker_copy():
    literals = set(script_literals(portal_page_js.JS))
    assert "Room speaker" in literals


def test_room_access_copy_covers_music_as_well_as_films():
    import portal_room_access

    for html in (portal_room_access.panel_html(), portal_room_access.people_html()):
        assert "What's playing and Up Next keep going on the TV or speaker." in html
        assert "current film" not in html


def test_allowlist_entries_still_exist():
    """A stale allowlist hides future jargon: every entry must still match real script copy."""
    literals = [t for m in (portal_page_js, portal_page_upload_js) for t in script_literals(m.JS)]
    literals += [m.JS for m in (portal_page_js, portal_page_upload_js)]
    for key in SCRIPT_ALLOWED:
        assert any(key in text for text in literals), key


def test_queue_contribution_dialog_uses_plain_guest_copy():
    """Inspect guest-visible contribution controls on the actual rendered room page."""
    import portal
    from html.parser import HTMLParser

    class Copy(HTMLParser):
        def __init__(self):
            super().__init__()
            self.values = {}
            self.current = None

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            key = attrs.get("id")
            if key in {"openUploadEntry", "linkSubmit", "linkPermission"}:
                assert key not in self.values, f"duplicate contribution control: {key}"
                self.current = key
                self.values[key] = attrs.get("title", "")

        def handle_data(self, data):
            if self.current:
                self.values[self.current] += data

        def handle_endtag(self, tag):
            if tag in {"button", "p"}:
                self.current = None

    copy = Copy()
    copy.feed(portal._page().decode("utf-8"))
    assert set(copy.values) == {"openUploadEntry", "linkSubmit", "linkPermission"}
    jargon = re.compile(r"\b(receivers?|hosts?|acquisitions?|acquire|worker|chunk|offset|advertised)\b", re.I)
    assert not [value for value in copy.values.values() if jargon.search(value)]
    assert "permission" in copy.values["linkPermission"]
