"""No updater attached (headless daemon, #3412): an honest neutral state, never a fake "up to date"."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import portal
import portal_page_js
import portal_update_status
from test_portal import PortalRig, decode, login


@pytest.fixture
def rig():
    value = PortalRig()
    yield value
    value.close()


def _get(rig):
    status, session, cookie = login(rig)
    assert status == 200
    status, body, _headers = rig.request("GET", "/api/update", cookie=cookie)
    return status, decode(body), (cookie, session["csrf"])


def test_get_without_an_updater_reports_unavailable_not_up_to_date(rig):
    assert rig.server.update_runner is None
    status, data, _cookie = _get(rig)
    assert status == 200 and data["ok"] is True
    assert data["state"] == "unavailable" and data["can_update"] is False and data["can_start"] is False
    home = data["home"]
    assert home["headline"] == "Updating from this page isn't available yet in this version."
    assert home["state"] == "unavailable" and home["action"] is None and home["tone"] not in ("warn", "ok")
    assert "up to date" not in json.dumps(data).lower()


def test_post_without_an_updater_still_refuses(rig):
    _status, _data, (cookie, csrf) = _get(rig)
    status, body, _headers = rig.request("POST", "/api/update", {"action": "check"}, cookie=cookie,
                                         csrf=csrf, origin=f"http://{rig.host}")
    assert status == 503  # nothing to run: refused, never accepted as if a check started
    assert decode(body)["error"] == "Updates are not available on this install"


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_header_shows_neutral_line_and_no_button_but_failures_stay_amber(rig):
    _status, payload, _cookie = _get(rig)
    js = portal_page_js.JS
    start = js.index('(function(){\n  const btn=document.getElementById("updateBtn")')
    block = js[start:js.index("\n})();", start) + len("\n})();")]
    harness = """
const assert=require("node:assert/strict");
const btn={hidden:false,disabled:false,dataset:{},addEventListener(){}};
const line={hidden:true,dataset:{}};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:line,addEventListener(){}};
const window={addEventListener(){}},clientHeaders={};
let csrf="paired",stalePage=false;
const reloadForChangedBuild=()=>false;
let payload=PAYLOAD,ok=true;
const fetch=async()=>({ok,json:async()=>ok?payload:{error:"down"}});
const post=async()=>({ok:true});
const setInterval=()=>1,clearInterval=()=>{},showError=()=>{};
let now=100000;Date.now=()=>now;
BLOCK
(async()=>{
  window.updateTick();await new Promise(setImmediate);
  assert.equal(btn.hidden,true);
  assert.equal(line.hidden,false);
  assert.equal(line.textContent,"Updating from this page isn't available yet in this version.");
  assert.notEqual(line.dataset.tone,"warn");
  ok=false;now+=60001;window.updateTick();await new Promise(setImmediate);
  assert.equal(line.dataset.tone,"warn");  // a real failure keeps the amber warning
  assert.match(line.textContent,/Update status unavailable/);
})().catch(e=>{console.error(e);process.exit(1)});
""".replace("PAYLOAD", json.dumps(payload)).replace("BLOCK", block)
    subprocess.run(["node", "-"], input=harness, text=True, check=True, timeout=30)


def test_settings_panel_hides_check_and_mesh_says_not_running():
    page = portal._page().decode()
    assert 'upCheck.hidden=d.state==="unavailable";' in page
    assert "Mesh isn't running · local room activity remains live." in page
    assert "Mesh service unavailable" not in page
    assert portal_update_status.unavailable_home()["action_label"] == ""
