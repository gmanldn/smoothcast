"""The Video pane's Help is a small "?" on a mouse layout and a full touch target on a phone."""
import pytest

import portal_audio_panel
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


@pytest.mark.parametrize("width", [320, 390, 768, 1100])
def test_compact_grids_keep_every_editor_reachable(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 900})
    try:
        for panel, selector, count in (
            (portal_audio_panel, "#audioShapingAdvanced", 3),
            (portal_video_panel, ".video-adjustment-grid", 4),
        ):
            markup = panel.panel_html().split("<script>")[0]
            page.set_content(
                "<!doctype html><style>body{margin:0;font:16px sans-serif;"
                "--sc-space-xs:4px;--sc-space-sm:8px;--sc-space-md:16px}</style>" + markup
            )
            grid = page.locator(selector)
            grid.evaluate("""el => {
                for (let node = el; node; node = node.parentElement) {
                    node.hidden = false;
                    if (node.tagName === 'DETAILS') node.open = true;
                }
            }""")
            cards = grid.locator(":scope > section, :scope > .video-adjustment")
            assert cards.count() == 4
            boxes = [card.bounding_box() for card in cards.all()]
            assert all(box and box["width"] > 0 and box["height"] > 0
                       and box["x"] >= 0 and box["x"] + box["width"] <= width + 1 for box in boxes)
            if width == 1100:
                assert len({box["y"] for box in boxes[-count:]}) == 1
            if panel is portal_video_panel and width == 1100:
                group = page.locator("#videoGroupQuality")
                rows = group.locator(".video-row")
                assert rows.count() == 4
                assert rows.first.bounding_box()["y"] == rows.nth(1).bounding_box()["y"]
                rows.first.locator("summary").click()
                assert rows.first.locator(".video-tooltip").is_visible()
            if width <= 390:
                assert len({box["y"] for box in boxes}) == 4
    finally:
        page.close()
