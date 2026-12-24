"""The Video pane's Help is a small "?" on a mouse layout and a full touch target on a phone."""
import pytest

import portal_video_panel

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch()
        except sync_api.Error as error:  # the browser build is optional on some runners
            pytest.skip(f"chromium unavailable: {error}")
        yield chromium
        chromium.close()


def _page(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 800})
    markup = portal_video_panel.panel_html().split("<script>")[0]
    page.set_content("<!doctype html><style>body{margin:0;font:16px sans-serif}</style>" + markup)
    return page


def test_help_sits_beside_its_control_on_a_wide_screen(browser):
    page = _page(browser, 1280)
    row = page.locator(".video-row").first
    label, chip = row.locator("label").bounding_box(), row.locator("summary").bounding_box()
    assert chip["width"] <= 32 and chip["height"] <= 32
    assert chip["x"] > label["x"] and abs((chip["y"] + chip["height"] / 2) - (label["y"] + label["height"] / 2)) < 16
    row.locator("summary").click()
    assert row.locator(".video-tooltip").bounding_box()["width"] > 100
    page.close()


def test_help_keeps_a_touch_sized_target_on_a_phone(browser):
    page = _page(browser, 390)
    chip = page.locator(".video-row summary").first.bounding_box()
    assert chip["width"] >= 44 and chip["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.close()
