"""Standalone screen and computer page button roles in an isolated browser.

Use production markup and styles, but remove executable scripts: these checks
must not connect to a real room, trigger a download or control a receiver.
"""
from __future__ import annotations

import re

import pytest

import design_tokens
import portal
import portal_screen_page
import ui_tokens
from browser_journeys import OPT_IN, SKIP_REASON, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_standalone_button_roles_and_accessibility(width, scheme):
    screen = portal_screen_page.screen_page().decode()
    nodes = (portal._NODES_HTML.replace("/*TOKENS*/", design_tokens.css() + ui_tokens.web_css())
             .replace("/*STANDALONE_BUTTONS*/", portal_screen_page.STANDALONE_BUTTON_CSS))
    from playwright.sync_api import expect

    with chromium() as browser:
        for markup, primary_id, secondary_id in (
            (screen, "#loginSubmit", "#homeLink"),
            (nodes, None, ".home-btn"),
        ):
            page = browser.new_page(viewport={"width": width, "height": 900})
            try:
                page.emulate_media(color_scheme=scheme)
                page.route("**/*", lambda route: route.abort())
                # Remove attributed and plain script tags before the browser sees them.
                inert = re.sub(r"<script\b[^>]*>.*?</script\s*>", "", markup, flags=re.S | re.I)
                assert not re.search(r"<script\b", inert, flags=re.I)
                page.set_content(inert)
                assert page.locator("script").count() == 0
                secondary = page.locator(secondary_id)
                assert secondary.evaluate("e => getComputedStyle(e).borderTopLeftRadius") == "12px"
                assert "rgb(16, 45, 73)" in secondary.evaluate("e => getComputedStyle(e).backgroundImage")
                assert secondary.evaluate("e => getComputedStyle(e).color") == "rgb(255, 255, 255)"
                if primary_id:
                    page.locator("#loginView").evaluate("e => e.hidden = false")
                    primary = page.locator(primary_id)
                    assert "rgb(36, 227, 237)" in primary.evaluate("e => getComputedStyle(e).backgroundImage")
                    assert primary.evaluate("e => getComputedStyle(e).color") == "rgb(7, 27, 45)"
                    primary.evaluate("e => e.disabled = true")
                    assert primary.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(40, 93, 140)"
                    expect(primary).to_have_css("box-shadow", "none")  # fades out over 160 ms
                    primary.evaluate("e => e.disabled = false")
                page.keyboard.press("Tab")
                secondary.focus()
                assert secondary.evaluate("e => e.matches(':focus-visible') && getComputedStyle(e).outlineWidth === '3px'")
                page.emulate_media(reduced_motion="reduce")
                assert secondary.evaluate("e => getComputedStyle(e).transitionDuration") == "0s"
                page.emulate_media(contrast="more")
                secondary.hover()
                assert secondary.evaluate("e => getComputedStyle(e).boxShadow") == "none"
                assert secondary.evaluate("e => getComputedStyle(e).backgroundImage") == "none"
                page.emulate_media(forced_colors="active")
                assert secondary.evaluate("e => getComputedStyle(e).backgroundImage") == "none"
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            finally:
                page.close()
