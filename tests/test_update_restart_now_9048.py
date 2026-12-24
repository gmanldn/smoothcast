"""While only open pages hold an app update, the host is offered "Restart now" (#9048).

Fake runner, fake clock and fulfilled ``/api/update`` answers: no restart, service,
receiver or network update is ever performed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal_update_runner
import portal_update_status
import update_admission
from test_portal import PortalRig
from test_portal_update_button_3987 import HARNESS, _block

SCRIPT = r"""
const base={ok:true,can_start:true,home:{state:"deferred",headline:"Update prepared",action:"check"}};
const held={state:"deferred",needs_restart:true,auto_restart:true,casting:false,bounce_blocked:"page_open",
  message:"Waiting for open SmoothCast pages to close."};
async function tick(extra){payload={...base,...extra};now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  await tick(held);
  assert.equal(btn.textContent,"Restart now");
  assert.equal(btn.disabled,false);
  assert.equal(btn.dataset.statusDetail,"Waiting for open pages");
  assert.equal(attrs["aria-label"],"Restart now. Update prepared. Press to restart now");
  // Something starts casting: the offer goes, even while the last refusal still says pages.
  await tick({...held,casting:true});
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.dataset.updateAction,"check");
  assert.ok(!/restart now/i.test(btn.title+attrs["aria-label"]),btn.title);
  // Host only.
  await tick({...held,can_start:false});
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.disabled,true);
  assert.ok(!/restart now/i.test(btn.title),btn.title);
  // Any other holder, or an update that needs no restart, is not offered either.
  await tick({...held,bounce_blocked:"uptime"});
  assert.equal(btn.textContent,"Update ready");
  await tick({...held,needs_restart:false});
  assert.notEqual(btn.textContent,"Restart now");
  // The press applies. A cast that began since the last poll only arms it.
  await tick(held);
  applied={ok:true,restarted:false,armed:true,message:"Waiting for playback."};
  payload={...base,...held,casting:true,restart_armed:true};
  await btn.click();
  assert.deepEqual(sent,[{}]);
  assert.equal(waits,0);
  assert.equal(btn.textContent,"Update ready");
})().catch(e=>{console.error(e);process.exitCode=1});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_only_a_page_held_update_offers_the_host_restart_now():
    prefix = HARNESS.split("BLOCK", 1)[0]
    result = subprocess.run(["node", "-"], input=prefix + _block() + SCRIPT,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


def _runner(casting, quits, clock):
    inner = SimpleNamespace(tip="c" * 40, check=lambda: None, snapshot=lambda: {"state": "available"})
    return portal_update_runner.PersistentStageRunner(
        inner, lambda: True, busy=lambda: casting[0], bounce=lambda tip: True,
        quit_app=lambda: quits.append("quit"), clock=clock, min_uptime=0, page_open=lambda: True)


def test_a_press_that_races_a_new_cast_never_restarts_over_it(monkeypatch):
    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    casting, quits, now = [False], [], [1000.0]
    runner = _runner(casting, quits, lambda: now[0])
    shown = runner.check()
    assert (shown["bounce_blocked"], shown["casting"]) == ("page_open", False)
    casting[0] = True  # after the host saw "Restart now", before the press arrived
    assert runner.snapshot()["casting"] is True
    assert runner.apply()["restarted"] is False
    assert quits == []


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="explicit opt-in: installed Playwright Chromium")
def test_host_sees_and_presses_restart_now_in_a_real_browser(monkeypatch):
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(update_admission, "shared", update_admission.Admission())
    casting, quits = [False], []
    runner = _runner(casting, quits, lambda: 1000.0)
    runner.check()
    posts = []

    def answer(route):
        if route.request.method == "POST":
            body = json.loads(route.request.post_data)
            if "action" not in body:  # the page shares this endpoint with host maintenance reads
                posts.append(body)
            return route.fulfill(json={"ok": True, "restarted": False, "armed": True,
                                       "message": "Restart armed."})
        snapshot = runner.snapshot()
        route.fulfill(json={"ok": True, "can_start": True, **snapshot,
                            "home": portal_update_status.home_status(snapshot, can_start=True)})

    rig = PortalRig()
    rig.server.pin_required = False
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-background-networking"])
            try:
                context = browser.new_context(viewport={"width": 390, "height": 800},
                                              service_workers="block")
                page = context.new_page()
                page.route("**/*", lambda route: route.continue_()
                           if route.request.url.startswith(origin + "/") else route.abort())
                page.route("**/api/update", answer)
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Restart now")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for()
                button = page.get_by_role("button", name="Restart now")
                button.wait_for(timeout=15000)
                assert button.is_enabled()
                assert button.evaluate("b => b.id === 'updateBtn' && b.scrollWidth <= b.clientWidth")
                casting[0] = True
                button.wait_for(state="hidden", timeout=15000)
                casting[0] = False
                button.click(timeout=15000)
                page.wait_for_function("() => document.getElementById('updateBtn').disabled === false")
                assert posts == [{}]
                assert quits == []
            finally:
                browser.close()
    finally:
        rig.close()
