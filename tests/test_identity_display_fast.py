"""Fast headless contracts for the full running-build identity (#623)."""
from __future__ import annotations

from html.parser import HTMLParser

import commit_identity
import portal
import portal_screen_page
import version


FIXTURE_SHA = "a" * 40
FIXTURE_DATETIME = "2026-11-28 0726"
FIXTURE_VERSION = "v4.5.6"
IDENTITY = commit_identity.display_label(
    FIXTURE_VERSION, FIXTURE_SHA, FIXTURE_DATETIME,
)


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
    assert IDENTITY == f"v4.5.6 - 2026-11-28 0726 - {commit_identity.release_codename('v4.5.6', FIXTURE_SHA)}"

    room = portal._page().decode()
    # The room shows version and codename inside the update button; no commit date.
    assert 'data-build="v4.5.6 - ' + commit_identity.release_codename("v4.5.6", FIXTURE_SHA) + '"' in room
    assert "2026-11-28" not in room[room.index('id="updateBtn"'):room.index('id="updateBtn"') + 200]
    screen = portal_screen_page.screen_page().decode()
    badge = _VersionBadge()
    badge.feed(screen)
    assert badge.text == IDENTITY
    assert badge.attrs["aria-label"] == f"Host version {IDENTITY}"
    assert "__SC_VERSION__" not in room and "__SC_VERSION__" not in screen

    room_css = portal._HTML[portal._HTML.index(".sc-version{"):
                            portal._HTML.index("}", portal._HTML.index(".sc-version{"))]
    screen_css = portal_screen_page._SCREEN_HTML[
        portal_screen_page._SCREEN_HTML.index(".screen-version{"):
        portal_screen_page._SCREEN_HTML.index(
            "}", portal_screen_page._SCREEN_HTML.index(".screen-version{"))]
    assert "white-space:normal" in room_css
    assert "white-space:normal" in screen_css


