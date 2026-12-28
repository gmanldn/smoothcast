"""The masthead keeps the logo top-left and the target chip on the right (#7886)."""
import os
import threading

import pytest

import portal

pytestmark = pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                                reason="explicit opt-in: installed Playwright Chromium")


@pytest.fixture(scope="module")
def server():
    srv = portal._PortalHTTPServer(("127.0.0.1", 0), "234567", lambda *_: {})
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("width", [360, 560, 761, 1100, 1440, 1920])
def test_logo_is_left_and_target_chip_is_right(server, width):
    from playwright.sync_api import sync_playwright

    origin = f"http://127.0.0.1:{server.server_address[1]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_context(service_workers="block").new_page()
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.wait_for_selector("#receiverChip", state="attached")
            page.evaluate("""() => {
                document.documentElement.classList.remove("sc-boot");
                document.getElementById("scBoot").hidden = true;
                document.getElementById("dashboard").hidden = false;
                window.scSyncReceiverChip({receiver:"x",receivers:[],
                    receiver_default:{state:"bound",name:"Google TV"}});
            }""")
            box = page.evaluate("""() => {
                const r = e => { const b = e.getBoundingClientRect(); return {l:b.left, r:b.right, t:b.top, b:b.bottom}; };
                return {bar:r(document.getElementById("appBar")), chip:r(document.getElementById("receiverChip")),
                        logo:r(document.querySelector("#appBar .site-mark")),
                        text:document.getElementById("receiverChip").textContent};
            }""")
            assert "Google TV" in box["text"]
            assert box["logo"]["l"] <= box["bar"]["l"] + 40, box
            assert box["chip"]["l"] > box["logo"]["r"], box
            assert box["bar"]["r"] - box["chip"]["r"] <= 40, box
            assert box["chip"]["l"] > width / 2 or width < 561, box
        finally:
            browser.close()
