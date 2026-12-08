"""Static contract checks for the live-poster asset (#635, #2076); no browser."""
from __future__ import annotations

import re
from html.parser import HTMLParser

import portal_live_poster as plp


def test_placeholders_are_all_substituted():
    assert "__" not in plp.CSS
    assert not re.search(r"__[A-Z_]+__", plp.SCRIPT)
    assert f"transition:opacity {plp.FADE_MS}ms" in plp.CSS
    assert (f"SETTLE={plp.SETTLE_MS},RETRY={plp.RETRY_MS},MAX_TRIES={plp.MAX_TRIES}") in plp.SCRIPT


def test_timing_constants_are_ordered_and_sane():
    assert 0 < plp.SETTLE_MS <= plp.RETRY_MS
    assert 0 < plp.MAX_TRIES <= 12 and plp.FADE_MS <= plp.RETRY_MS


def test_panel_html_wraps_style_and_script_once():
    html = plp.panel_html()
    class Fragment(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.tags = []
            self.ends = []
            self.parts = {}
            self.active = None

        def handle_starttag(self, tag, attrs):
            self.tags.append((tag, dict(attrs)))
            if tag in {"style", "script"}:
                self.active = tag
                self.parts[tag] = ""

        def handle_endtag(self, tag):
            self.ends.append(tag)
            if tag == self.active:
                self.active = None

        def handle_data(self, data):
            if self.active:
                self.parts[self.active] += data

    fragment = Fragment()
    fragment.feed(html)
    fragment.close()
    # Two intentional brand fragments: the idle poster card and the live
    # Now Playing watermark each wrap the shared brand scene exactly once;
    # style and script stay single-source.
    template_ids = [attrs.get("id") for tag, attrs in fragment.tags if tag == "template"]
    assert fragment.tags[0] == ("template", {"id": "scIdleBrand"})
    assert template_ids == ["scIdleBrand", "scLiveBrand"]
    for tag, asset in (("style", plp.CSS), ("script", plp.SCRIPT)):
        assert [name for name, _ in fragment.tags].count(tag) == 1
        assert fragment.ends.count(tag) == 1
        assert fragment.parts[tag] == asset
    assert fragment.ends[-1] == "script"
    assert "</script" not in plp.SCRIPT  # cannot terminate the tag early


def test_script_brackets_balance():
    body = re.sub(r'"(?:\\.|[^"\\])*"', '""', plp.SCRIPT)
    body = re.sub(r"//[^\n]*", "", body)
    for open_, close in ("()", "{}", "[]"):
        assert body.count(open_) == body.count(close), open_


def test_privacy_and_cost_guards_present():
    s = plp.SCRIPT
    assert '"/api/preview"' in s and '"/api/cover"' in s and 'credentials:"same-origin"' in s
    assert '"X-CSRF-Token"' in s            # state-changing POST carries the session token
    assert "blob.size>MAX_FRAME" in s       # bounded response size
    assert "setInterval" not in s           # never a refresh loop while playing (owner contract)
    assert "AbortController" in s and "TIMEOUT" in s
    assert "https://" not in s and "http://" not in s  # no external assets
    assert "blob:" not in plp.CSS and "url(" not in plp.CSS


def test_accessibility_and_motion_hooks():
    assert 'setAttribute("role","img")' in plp.SCRIPT
    assert 'setAttribute("aria-hidden","true")' in plp.SCRIPT
    assert "prefers-reduced-motion:reduce" in plp.CSS
    assert "#livePoster[hidden]{display:none}" in plp.CSS
    assert 'data-kind="art"' in plp.CSS and 'data-kind="placeholder"' in plp.CSS
