"""Real DOM geometry and keyboard contract for the compact local-player controls."""
import shutil

import pytest

import portal_local_preview as local


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        try:
            instance = pw.chromium.launch(headless=True, executable_path=shutil.which("chromium"),
                                          args=["--disable-background-networking"])
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width": 1000, "height": 800}, service_workers="block")
    page = context.new_page()
    page.route("**/*", lambda route: route.abort())
    # A minimal page shell, with the real component markup and stylesheet.
    page.set_content("""<style>
      :root{font:16px system-ui,sans-serif;--sc-radius-sm:6px;--sc-space-md:12px}
      *{box-sizing:border-box} [hidden]{display:none!important}
      body{margin:16px} label{display:block;margin:12px 0 6px}
      button,select,input{font:inherit;padding:8px;min-height:44px}
    </style>""" + "<style>" + local.CSS + "</style>" + local.HTML)
    page.evaluate("""() => {
      for(const id of ['localPreview','localPreviewControls','localPicture'])
        document.getElementById(id).hidden=false;
      document.getElementById('localDialogueReplay').disabled=false;
      document.getElementById('localPreview').open=true;  // closed until the guest opens it (#9388)
    }""")
    yield page
    context.close()


@pytest.mark.parametrize("width", [320, 360, 768, 1280])
def test_everyday_controls_visible_and_options_collapsed(page, width):
    page.set_viewport_size({"width": width, "height": 800})
    panel = page.locator("#localPreviewControls")
    for name in ["localPreviewPrevious", "localPreviewNext", "localPreviewBack",
                 "localPreviewForward", "localDialogueReplay", "localPreviewMute", "localPreviewVolume"]:
        control = page.locator("#" + name)
        assert control.is_visible()
        assert control.bounding_box()["height"] >= 44
    for name in ["localPreviewRate", "localDialogueLength", "localPreviewAutoplay", "localPicture"]:
        assert not page.locator("#" + name).is_visible()
    summary = page.locator("#localPlaybackOptions > summary")
    assert summary.is_visible() and summary.bounding_box()["height"] >= 44
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    closed_height = panel.bounding_box()["height"]
    summary.focus()
    page.keyboard.press("Enter")
    assert page.locator("#localPlaybackOptions").evaluate("el=>el.open")
    assert panel.bounding_box()["height"] > closed_height
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    for name in ["localPreviewRate", "localDialogueLength", "localPreviewAutoplay", "localPicture"]:
        assert page.locator("#" + name).is_visible()
    page.locator("#localPreviewRate").select_option("1.5")
    page.locator("#localDialogueLength").select_option("5")
    page.locator("#localPreviewAutoplay").uncheck()
    page.locator("#localPicture > summary").click()
    assert page.locator("#localPictureFit").is_visible()
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    summary.click()
    assert not page.locator("#localPreviewRate").is_visible()
    summary.click()
    assert page.locator("#localPreviewRate").input_value() == "1.5"
    assert page.locator("#localDialogueLength").input_value() == "5"
    assert not page.locator("#localPreviewAutoplay").is_checked()


def test_wide_transport_shares_one_row_without_hiding_controls(page):
    page.set_viewport_size({"width": 1280, "height": 800})
    positions = [page.locator("#" + name).bounding_box()["y"] for name in
                 ["localPreviewPrevious", "localPreviewNext", "localPreviewBack",
                  "localPreviewForward", "localDialogueReplay", "localPreviewMute"]]
    assert max(positions) - min(positions) < 2
