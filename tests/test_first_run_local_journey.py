"""Real DOM onboarding contract: a local-first journey without implicit playback."""
import shutil

import pytest

from portal_first_run import SCRIPT


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        try:
            chromium = pw.chromium.launch(headless=True, executable_path=shutil.which("chromium"),
                                          args=["--disable-background-networking"])
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        yield chromium
        chromium.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width": 360, "height": 800}, service_workers="block")
    page = context.new_page()
    page.route("**/*", lambda route: route.abort())
    page.set_content('''<div class="home-workspace"><section id="playback">
      <div id="localPreview" hidden><button id="localPreviewPlay" disabled>Play here</button></div>
    </section></div>''')
    page.evaluate('''() => {
      window.shortcutState={queue_total:1,receiver:"",active:false};
      window.localActive=false;
      window.scLocalPreview={active:()=>window.localActive};
      window.playCalls=0;
      document.querySelector('#localPreviewPlay').onclick=()=>window.playCalls++;
    }''')
    page.add_script_tag(content=SCRIPT)
    yield page
    context.close()


def local_available(page, available):
    page.evaluate('''available => {
      document.querySelector('#localPreview').hidden=!available;
      document.querySelector('#localPreviewPlay').disabled=!available;
      window.scSyncGetStarted();
    }''', available)


def test_local_shortcut_follows_real_control_and_only_moves_focus(page):
    shortcut = page.locator("#getStartedLocal")
    assert shortcut.count() == 1
    assert not shortcut.is_visible()
    local_available(page, True)
    assert shortcut.is_visible()
    shortcut.click()
    assert page.locator("#localPreviewPlay").evaluate("el=>el===document.activeElement")
    assert page.evaluate("window.playCalls") == 0
    local_available(page, False)
    assert not shortcut.is_visible()


def test_local_shortcut_rechecks_availability_at_activation(page):
    local_available(page, True)
    shortcut = page.locator("#getStartedLocal")
    assert shortcut.count() == 1 and shortcut.is_visible()
    page.evaluate("document.querySelector('#localPreviewPlay').disabled=true")
    shortcut.click()
    assert not shortcut.is_visible()
    assert page.evaluate("window.playCalls") == 0
    assert not page.locator("#localPreviewPlay").evaluate("el=>el===document.activeElement")


@pytest.mark.parametrize("label", ["Ready", "Playing", "Offline"])
def test_general_room_state_is_not_connection_evidence(page, label):
    page.evaluate('''label => {
      window.shortcutState={queue_total:0,receiver:"Living room TV",state_label:label};
      window.scSyncGetStarted();
    }''', label)
    assert "Selected: Living room TV" in page.locator("#getStartedTarget").inner_text()
    assert "Check its connection" in page.locator("#getStartedTarget").inner_text()
    assert not page.locator("#getStartedHealth").is_visible()


def test_missing_discovery_is_not_confirmed_empty(page):
    page.evaluate("window.shortcutState.receivers=[];window.scSyncGetStarted()")
    health = page.locator("#getStartedHealth")
    assert health.is_visible()
    assert "Nothing found" in health.inner_text()
    page.evaluate("delete window.shortcutState.receivers;window.scSyncGetStarted()")
    assert not health.is_visible()


def test_local_playback_still_hides_onboarding(page):
    local_available(page, True)
    page.evaluate("window.localActive=true;window.dispatchEvent(new Event('sc-local-preview-change'))")
    assert not page.locator("#getStarted").is_visible()
    page.evaluate("window.localActive=false;window.dispatchEvent(new Event('sc-local-preview-change'))")
    assert page.locator("#getStarted").is_visible()
    assert page.evaluate("window.playCalls") == 0


def set_discovery(page, rows, screens=()):
    page.evaluate('''({rows,screens})=>{
      window.shortcutState={queue_total:0,receiver:"",active:false,receivers:rows,screens};
      window.scSyncGetStarted();
    }''', {"rows": rows, "screens": list(screens)})
    return page.locator("#getStartedTarget .get-started-detail").inner_text()


def test_discovery_separates_selectable_unavailable_and_unknown(page):
    detail = set_discovery(page, [
        {"name": "Kitchen speaker", "selectable": True},
        {"name": "Bedroom TV", "selectable": False},
        {"name": "Old TV"},
        {"name": "Other TV", "selectable": "true"},
    ])
    assert detail == ("Choose in Settings on this computer: Kitchen speaker. "
                      "Not available yet: Bedroom TV. "
                      "Check availability in Settings: Old TV, Other TV.")
    assert not page.locator("#getStartedHealth").is_visible()
    assert page.evaluate("window.playCalls") == 0


def test_availability_changes_repaint_without_renaming_device(page):
    for selectable, expected in [
        (True, "Choose in Settings on this computer: TV."),
        (False, "Not available yet: TV."),
        (None, "Check availability in Settings: TV."),
        (True, "Choose in Settings on this computer: TV."),
    ]:
        assert set_discovery(page, [{"name": "TV", "selectable": selectable}]) == expected
    assert page.evaluate("window.playCalls") == 0


def test_empty_receiver_discovery_does_not_contradict_open_screens(page):
    detail = set_discovery(page, [], [{"id": "browser-screen"}])
    assert "1 screen is open" in detail
    health = page.locator("#getStartedHealth")
    assert health.is_visible()
    assert "No additional TVs or speakers discovered yet" in health.inner_text()
    set_discovery(page, [])
    assert "Nothing found" in health.inner_text()
