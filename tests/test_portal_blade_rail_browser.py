"""Real headless browser geometry for the adaptive desktop blade rail."""
from __future__ import annotations

import os

import pytest

from test_portal import PortalRig

pytestmark = pytest.mark.skipif(
    os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
    reason="explicit opt-in: installed Playwright Chromium",
)


def test_blade_rail_fills_height_without_covering_tagline():
    from playwright.sync_api import sync_playwright

    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": 1440, "height": 900},
                                          service_workers="block")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#loginForm").wait_for(state="visible")
            page.locator("#name").fill("Rail geometry")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")
            nav = page.locator("#dashboard > nav")
            links = nav.locator("a:visible")
            tagline = page.locator(".site-tagline")
            tagline.wait_for(state="visible")
            rail = nav.bounding_box()
            tag = tagline.bounding_box()
            masthead = page.locator("#appBar").bounding_box()
            logo = page.locator("#appBar h1").bounding_box()
            assert tagline.count() == 1
            assert page.locator("#appBar .site-tagline").count() == 1
            assert page.locator("main .site-tagline").count() == 0
            assert tag["x"] >= logo["x"] + logo["width"] - 1
            assert tag["y"] >= masthead["y"] - 1
            assert tag["y"] + tag["height"] <= rail["y"] + 1
            assert tag["x"] + tag["width"] <= masthead["x"] + masthead["width"] + 1
            assert abs(rail["y"] + rail["height"] - 900) <= 2
            boxes = [link.bounding_box() for link in links.all()]
            assert len(boxes) >= 7
            assert min(box["height"] for box in boxes) >= 44
            assert max(box["height"] for box in boxes) - min(box["height"] for box in boxes) <= 2
            assert rail["y"] + rail["height"] - boxes[-1]["y"] - boxes[-1]["height"] <= 20

            # Short desktop: keep the minimum target size and scroll to the last blade.
            page.set_viewport_size({"width": 1440, "height": 360})
            assert nav.evaluate("(el) => el.scrollHeight > el.clientHeight")
            links.last.scroll_into_view_if_needed()
            last = links.last.bounding_box()
            assert last["height"] >= 44
            assert last["y"] + last["height"] <= 362  # layout-limit: 360px viewport plus 2px sub-pixel slack for the last 44px link

            # Narrow layout must remain a horizontal strip, not a fixed left overlay.
            page.set_viewport_size({"width": 390, "height": 800})
            assert nav.evaluate("(el) => getComputedStyle(el).position") != "fixed"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert tagline.is_visible()
            browser.close()
    finally:
        rig.close()


def test_owner_navigation_order_survives_resizing_and_rail_collapse():
    from playwright.sync_api import expect, sync_playwright

    expected = ["#homePanel", "#queuePanel", "#findPanel", "#mediaPanel",
                "#audioPanel", "#videoPanel", "#peoplePanel", "#meshPanel",
                "#projectsPanel", "#advancedPanel"]
    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900},
                                        service_workers="block")
                page.route("**/*", lambda route: route.continue_()
                           if route.request.url.startswith(origin + "/") else route.abort())
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Rail order")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for(state="visible")
                nav = page.locator("#dashboard > nav")
                toggle = page.locator("#roomRailToggle")
                dashboard = page.locator("#dashboard")

                def check_order(vertical):
                    result = nav.evaluate("""(nav, vertical) => {
                        const links=[...nav.querySelectorAll('a')];
                        return {dom:links.map(e=>e.hash),
                                visual:[...links].sort((a,b)=>vertical
                                    ? a.getBoundingClientRect().top-b.getBoundingClientRect().top
                                    : a.getBoundingClientRect().left-b.getBoundingClientRect().left).map(e=>e.hash),
                                visible:links.every(e=>e.getBoundingClientRect().width>0&&
                                                        e.getBoundingClientRect().height>0)};
                    }""", vertical)
                    assert result["dom"] == expected
                    assert result["visual"] == expected
                    assert result["visible"]
                    expect(nav.locator("a").nth(2)).to_have_attribute("aria-label", "Find")

                # Set a deterministic initial state without relying on a browser's saved preference.
                if dashboard.get_attribute("data-room-rail-collapsed") == "true":
                    toggle.click()
                check_order(True)
                toggle.click()
                expect(dashboard).to_have_attribute("data-room-rail-collapsed", "true")
                check_order(True)
                page.set_viewport_size({"width": 390, "height": 800})
                check_order(False)
                page.set_viewport_size({"width": 1440, "height": 900})
                check_order(True)
                # Crossing the desktop breakpoint resets the rail to expanded (portal_page_js).
                expect(toggle).to_have_attribute("aria-expanded", "true")
                toggle.click()
                expect(toggle).to_have_attribute("aria-expanded", "false")
                toggle.click()
                expect(toggle).to_have_attribute("aria-expanded", "true")
                check_order(True)
            finally:
                browser.close()
    finally:
        rig.close()


MASTHEAD_WIDTHS = (320, 390, 760, 761, 960, 961, 1280, 1440)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_masthead_contract_holds_at_every_breakpoint_edge_and_colour_scheme(scheme):
    """One masthead, one tagline, readable and inside the bar, with no sideways scroll (#7621)."""
    from playwright.sync_api import sync_playwright

    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": 1440, "height": 900},
                                          color_scheme=scheme, service_workers="block")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#loginForm").wait_for(state="visible")
            page.locator("#name").fill("Masthead matrix")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")
            tagline = page.locator(".site-tagline")
            tagline.wait_for(state="visible")
            wording = tagline.inner_text().strip()
            assert wording
            for width in MASTHEAD_WIDTHS:
                page.set_viewport_size({"width": width, "height": 800})
                where = f"{scheme} @ {width}px"
                assert page.locator("#appBar").count() == 1, where
                assert tagline.count() == 1, where
                assert page.locator("#appBar .site-tagline").count() == 1, where
                assert page.locator("main .site-tagline").count() == 0, where
                assert tagline.inner_text().strip() == wording, where
                tag, bar = tagline.bounding_box(), page.locator("#appBar").bounding_box()
                logo = page.locator("#appBar .brand").bounding_box()
                assert tag["width"] > 0 and tag["height"] > 0, where
                assert tag["x"] >= bar["x"] - 1 and tag["x"] + tag["width"] <= bar["x"] + bar["width"] + 1, where
                assert tag["y"] >= bar["y"] - 1 and tag["y"] + tag["height"] <= bar["y"] + bar["height"] + 1, where
                assert logo["x"] <= bar["x"] + 24, f"logo not top-left: {where}"
                assert logo["y"] <= bar["y"] + 12, f"logo not at the top: {where}"
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), where
                size = tagline.evaluate("(el) => parseFloat(getComputedStyle(el).fontSize)")
                assert size >= 11, f"tagline too small to read: {where}"
            browser.close()
    finally:
        rig.close()


def test_catalogued_pane_titles_remain_visible_in_forced_colours():
    """Every navigable pane keeps its labelled title in the visible content area."""
    from playwright.sync_api import sync_playwright

    import ui_tokens

    panes = [item["web"] for item in ui_tokens.ROOM_SECTIONS
             if item.get("web") and item.get("web_nav", True) is not False]
    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            context = browser.new_context(viewport={"width": 1100, "height": 800},
                                          forced_colors="active", service_workers="block")
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin + "/") else route.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#loginForm").wait_for(state="visible")
            page.locator("#name").fill("Pane title accessibility")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible")

            for width in (390, 760, 761, 960, 961, 1440):
                page.set_viewport_size({"width": width, "height": 800})
                for pane in panes:
                    link = page.locator(f'#dashboard > nav a[href="#{pane}"]')
                    link.click()
                    panel = page.locator(f"#{pane}")
                    panel.wait_for(state="visible")
                    heading_id = panel.get_attribute("aria-labelledby")
                    assert heading_id, (width, pane, "missing aria-labelledby")
                    heading = page.locator(f"#{heading_id}")
                    assert heading.is_visible(), (width, pane, heading_id)
                    geometry = page.evaluate("""([panelId, headingId]) => {
                        const panel=document.getElementById(panelId);
                        const heading=document.getElementById(headingId);
                        const p=panel.getBoundingClientRect();
                        const h=heading.getBoundingClientRect();
                        const style=getComputedStyle(heading);
                        return {text:heading.innerText.trim(), tag:heading.tagName,
                                title:heading.classList.contains("pane-title"),
                                top:h.top,bottom:h.bottom,panelTop:p.top,panelBottom:p.bottom,
                                textShadow:style.textShadow,decoration:style.textDecorationLine,
                                scrollWidth:document.documentElement.scrollWidth,
                                clientWidth:document.documentElement.clientWidth};
                    }""", [pane, heading_id])
                    case = (width, pane, heading_id)
                    assert geometry["text"], case
                    assert geometry["tag"] == "H2" and geometry["title"], case
                    assert geometry["top"] >= geometry["panelTop"] - 1, case
                    assert geometry["bottom"] <= geometry["panelBottom"] + 1, case
                    assert geometry["top"] < geometry["panelTop"] + 120, case
                    assert geometry["textShadow"] == "none", case
                    assert "underline" in geometry["decoration"], case
                    assert geometry["scrollWidth"] <= geometry["clientWidth"] + 1, case
            browser.close()
    finally:
        rig.close()
