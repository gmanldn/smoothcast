"""Every command button the room renders carries the main-button tag (#9978)."""
import pytest

import portal_button_tags
from portal_page_finish_css import CSS
from test_portal import PortalRig


def test_disabled_and_enabled_main_buttons_both_glow():
    disabled = [body for body in CSS.split("}") if "background:var(--button-disabled);" in body]
    assert any("var(--button-glow)" in body for body in disabled)


def test_every_command_button_is_tagged_including_ones_added_later():
    sync_api = pytest.importorskip("playwright.sync_api")
    rig = PortalRig(queue=[])
    rig.server.pin_required = False
    try:
        with sync_api.sync_playwright() as play:
            try:
                browser = play.chromium.launch(headless=True)
            except sync_api.Error as exc:
                pytest.skip(f"Chromium unavailable: {exc}")
            page = browser.new_page()
            page.goto(f"http://{rig.host}/")
            page.locator("#name").fill("Sam")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            page.evaluate("""()=>{const d=document.getElementById('dashboard');
              d.insertAdjacentHTML('beforeend','<button id=lateAction>Later action</button><button id=lateTab role=tab>A tab</button>')}""")
            page.wait_for_function("() => document.getElementById('lateAction').dataset.entryAction === 'true'")
            missing = page.evaluate("""skip=>[...document.querySelectorAll('button')]
              .filter(b=>b.textContent.trim().length>1&&!b.matches(skip)&&!b.hasAttribute('data-entry-action'))
              .map(b=>b.id||b.textContent)""", portal_button_tags.SKIP)
            assert missing == []
            assert page.locator("#lateTab").get_attribute("data-entry-action") is None
            browser.close()
    finally:
        rig.close()
