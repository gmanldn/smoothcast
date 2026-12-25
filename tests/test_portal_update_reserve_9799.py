"""The header holds the update control's place while its first answer is pending (#9799)."""
from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from portal_page_update_js import JS

_NODE = r"""
const assert=require("node:assert/strict");
let watch=null;
const btn={hidden:true,disabled:false,textContent:"",dataset:{},addEventListener(){}};
const room={hidden:true};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:id==="dashboard"?room:null,addEventListener(){}};
const window={addEventListener(){}};
class MutationObserver{constructor(fn){watch=fn}observe(){}}
const setInterval=()=>0,$=()=>null;
__JS__
assert.equal(btn.hidden,true,"the sign-in page shows no update control");
room.hidden=false;watch();
assert.equal(btn.hidden,false);assert.equal(btn.disabled,true);assert.equal(btn.textContent,"Checking updates…");
btn.textContent="Up to date";watch();
assert.equal(btn.textContent,"Up to date","an answered control is left alone");
console.log("ok");
process.exit(0);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_joining_the_room_holds_the_update_controls_place_in_node():
    script = _NODE.replace("__JS__", JS.split("// Session-local restoration", 1)[0])
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")
@pytest.mark.parametrize("width,height", [(390, 100), (700, 112), (900, 112)])
def test_browser_header_does_not_grow_when_the_update_answer_lands(width, height):
    api = pytest.importorskip("playwright.sync_api")
    from test_portal import PortalRig

    rig = PortalRig()
    rig.server.pin_required = False
    rig.server.dispatch = lambda action, payload: (
        {"state": "STOPPED", "active": False, "queue": []} if action == "status" else "accepted")
    origin = f"http://{rig.host}"
    try:
        with api.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            except api.Error as exc:
                pytest.skip(f"Chromium is not installed: {exc}")
            page = browser.new_context(viewport={"width": width, "height": 900}, service_workers="block").new_page()
            held = []

            def route(r):
                if r.request.url == origin + "/api/update":
                    held.append(r)
                elif r.request.url.startswith(origin + "/"):
                    r.continue_()
                else:
                    r.abort()

            page.route("**/*", route)
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Snap")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for(state="visible", timeout=10000)
            frame = "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))"
            deadline = time.monotonic() + 10
            while not held and time.monotonic() < deadline:
                page.evaluate(frame)  # also lets the route handler run
            assert held, "the update status was never requested"
            page.evaluate(frame)  # the joined room has been laid out
            bar, room = page.locator("#appBar"), page.locator("#dashboard")
            before = bar.bounding_box()["height"], room.bounding_box()["y"]
            held[0].continue_()
            page.locator("#updateBtn[data-update-state]").wait_for(timeout=5000)
            after = bar.bounding_box()["height"], room.bounding_box()["y"]
            assert after == pytest.approx(before, abs=1), (before, after)
            assert after[0] == pytest.approx(height, abs=1)
            browser.close()
    finally:
        rig.server.shutdown()
        rig.server.server_close()
