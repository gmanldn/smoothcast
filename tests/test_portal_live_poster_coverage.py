"""Static contract checks for the live-poster asset (#635, #2076); no browser."""
from __future__ import annotations

import re

import portal_live_poster as plp


def test_placeholders_are_all_substituted():
    assert "__" not in plp.CSS
    assert not re.search(r"__[A-Z_]+__", plp.SCRIPT)
    assert f"transition:opacity {plp.FADE_MS}ms" in plp.CSS
    assert (f"REFRESH={plp.REFRESH_PLAYING_MS},MIN_GAP={plp.MIN_GAP_MS},"
            f"MAX_BACKOFF={plp.MAX_BACKOFF_MS}") in plp.SCRIPT


def test_timing_constants_are_ordered_and_sane():
    assert 0 < plp.MIN_GAP_MS <= plp.REFRESH_PLAYING_MS <= plp.MAX_BACKOFF_MS
    assert plp.FADE_MS < plp.MIN_GAP_MS


def test_panel_html_wraps_style_and_script_once():
    html = plp.panel_html()
    assert html.startswith("<style>") and html.endswith("</script>")
    assert html.count("<script") == 1 and html.count("</script>") == 1
    assert plp.CSS in html and plp.SCRIPT in html
    assert "</script" not in plp.SCRIPT  # cannot terminate the tag early


def test_script_brackets_balance():
    body = re.sub(r'"(?:\\.|[^"\\])*"', '""', plp.SCRIPT)
    body = re.sub(r"//[^\n]*", "", body)
    for open_, close in ("()", "{}", "[]"):
        assert body.count(open_) == body.count(close), open_


def test_privacy_and_cost_guards_present():
    s = plp.SCRIPT
    assert 'fetch("/api/preview"' in s and 'credentials:"same-origin"' in s
    assert '"X-CSRF-Token"' in s            # state-changing POST carries the session token
    assert "blob.size>MAX_BYTES" in s       # bounded response size
    assert "document.hidden" in s           # no polling while the tab is hidden
    assert "AbortController" in s and "TIMEOUT" in s
    assert "r.status===409" in s            # stale token is not a failure
    assert "https://" not in s and "http://" not in s  # no external assets
    assert "blob:" not in plp.CSS and "url(" not in plp.CSS


def test_accessibility_and_motion_hooks():
    assert 'setAttribute("role","img")' in plp.SCRIPT
    assert 'setAttribute("aria-hidden","true")' in plp.SCRIPT
    assert "prefers-reduced-motion:reduce" in plp.CSS
    assert "#livePoster[hidden]{display:none}" in plp.CSS
