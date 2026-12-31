"""Modal dialogs that are direct children of the Live pane stay centred (Refs #9595)."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
import portal_page_facts_js


def test_live_pane_margin_reset_spares_dialogs():
    css = portal._HTML
    assert css.index("#homePanel>*{margin:0}") < css.index("#homePanel>dialog{margin:auto}")


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")
def test_browser_live_pane_dialogs_open_centred():
    api = pytest.importorskip("playwright.sync_api")
    markup = re.sub(r"<script\b.*?</script>", "", portal._HTML, flags=re.S)
    with api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except api.Error as exc:
            pytest.skip(f"Chromium is not installed: {exc}")
        for width, height in ((1440, 900), (390, 844)):
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route("**/*", lambda route: route.abort())
            page.set_content(markup)
            page.evaluate("document.getElementById('dashboard').hidden=false")
            page.evaluate(portal_page_facts_js.SCRIPT)  # the markup above has no page script
            for dialog in ("subtitlesDialog", "pictureDialog"):
                page.evaluate("id=>document.getElementById(id).showModal()", dialog)
                box = page.locator(f"#{dialog}").bounding_box()
                assert abs(box["x"] - (width - box["x"] - box["width"])) < 2, (dialog, width, box)
                assert abs(box["y"] - (height - box["y"] - box["height"])) < 2, (dialog, height, box)
                page.evaluate("id=>document.getElementById(id).close()", dialog)
            page.close()
        browser.close()
