"""Web home update control contract: no browser or real receiver required."""
import json
import shutil
import subprocess

import pytest

import portal_page_js
import portal_update_status


def test_update_header_discoverable_for_authorized_viewer():
    for state in ("idle", "current", "failed"):
        assert portal_update_status.home_status({"state": state}, can_start=True)["action"] == "check"
        assert portal_update_status.home_status({"state": state}, can_start=False)["action"] is None
    script = portal_page_js.JS
    assert 'd.can_start&&h?.action==="check"' in script
    assert 'await post("/api/update",{action:"check"})' in script
    assert "Update status unavailable. Open Settings" in script
    assert 'btn.dataset.updateAction="check"' in script
    assert "btn.dataset.action" not in script
    assert 'path==="/api/update"&&typeof d.message==="string"' in script


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_header_state_and_check_click_in_isolated_javascript():
    js = portal_page_js.JS
    start = js.index('(function(){\n  const btn=document.getElementById("updateBtn")')
    block = js[start:js.index("\n})();", start) + len("\n})();")]
    payload = {"ok": True, "state": "current", "can_start": True,
               "home": portal_update_status.home_status({"state": "current"}, can_start=True)}
    harness = """
const assert=require("node:assert/strict");
const attributes={};
const btn={hidden:true,disabled:false,dataset:{},addEventListener(_event,fn){this.click=fn},
  setAttribute(name,value){attributes[name]=value},removeAttribute(name){delete attributes[name]}};
const line={hidden:true,dataset:{}};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:line,addEventListener(){}};
const window={addEventListener(){}},clientHeaders={};
let csrf="paired",stalePage=false,builds=[];
const reloadForChangedBuild=d=>{if(d?.build==="new"){builds.push(d.build);return true}return false};
let sent=[];
let payload=PAYLOAD;
let paths=[],config={build:"old"},updateHttpOk=true;
const fetch=async path=>{
  paths.push(path);
  const isConfig=path==="/api/config";
  return {ok:isConfig||updateHttpOk,json:async()=>isConfig?config:payload};
};
const post=async(path,body)=>{sent.push([path,body]);return {ok:true}};
let ticks=[];
const setInterval=(fn,ms)=>{ticks.push([fn,ms]);return ticks.length},clearInterval=()=>{};
const showError=()=>{};
let now=100000;
Date.now=()=>now;
BLOCK
(async()=>{
  window.updateTick(); await new Promise(setImmediate);
  assert.equal(btn.hidden,false);
  assert.equal(btn.textContent,"Check for updates");
  assert.equal(btn.dataset.action,undefined); // not a playback transport action
  assert.equal(btn.dataset.updateAction,"check");
  const healthyTick=ticks.find(([,ms])=>ms===5000)[0];
  const initialRequests=paths.length;
  now+=4999; healthyTick(); await new Promise(setImmediate);
  assert.equal(paths.length,initialRequests,"healthy cadence must not overpoll");
  now+=1; healthyTick(); healthyTick(); await new Promise(setImmediate);
  assert.equal(paths.length,initialRequests+1,"five-second cadence coalesces concurrent ticks");
  await btn.click();
  assert.deepEqual(sent,[["/api/update",{action:"check"}]]);
  payload={ok:true,state:"available",can_start:false,home:{headline:"Update ready",action:null}};
  now+=60001; window.updateTick(); await new Promise(setImmediate);
  assert.equal(btn.hidden,false);
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateAction,undefined);
  assert.match(btn.title,/SmoothCast computer/);
  assert.match(attributes["aria-label"],/SmoothCast computer/);
  assert.equal(line.hidden,true);
  await btn.click();
  assert.equal(sent.length,1,"unauthorised clients cannot send update commands");
  updateHttpOk=false; payload={ok:false}; now+=60001;
  window.updateTick(); await new Promise(setImmediate);
  assert.deepEqual(paths.slice(-2),["/api/update","/api/config"],"HTTP failure checks public build");
  assert.equal(line.hidden,true);
  assert.equal(btn.hidden,false);
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.statusDetail,"Reconnecting");
  assert.match(btn.textContent,/Update status unavailable/);
  assert.match(attributes["aria-label"],/retry after reconnecting/);
  const idleTick=healthyTick;
  for(const delay of [20000,40000,60000,60000]){
    const failedRequests=paths.length;
    now+=delay-1; idleTick(); await new Promise(setImmediate);
    assert.equal(paths.length,failedRequests,"failure backoff must not poll early");
    now+=1; idleTick(); idleTick(); await new Promise(setImmediate);
    assert.equal(paths.length,failedRequests+2,"one failed update and one public build check");
    assert.deepEqual(paths.slice(-2),["/api/update","/api/config"]);
    assert.equal(btn.dataset.statusDetail,"Reconnecting");
  }
  updateHttpOk=true;
  payload={ok:true,state:"available",can_start:true,home:{headline:"Update ready",restarts:true}};
  const recoveryRequests=paths.length;
  now+=59999; idleTick(); await new Promise(setImmediate);
  assert.equal(paths.length,recoveryRequests);
  now+=1; idleTick(); await new Promise(setImmediate);
  assert.equal(paths.length,recoveryRequests+1,"healthy response recovers without extra requests");
  assert.equal(btn.hidden,false);
  assert.equal(btn.textContent,"Update and restart page");
  payload={ok:true,state:"deferred",can_start:true,needs_restart:true,auto_restart:true,casting:true,
    candidate_label:"v2.6.527",home:{headline:"Update prepared"}};
  now+=5000; idleTick(); await new Promise(setImmediate);
  assert.equal(btn.hidden,false);
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateReady,"queued");
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.dataset.statusTone,"warn");
  assert.equal(line.hidden,true);
  assert.match(btn.title,/v2.6.527/);
  assert.equal(sent.length,1); // passive indicator never requests a restart
  payload={...payload,casting:false};
  now+=5000; idleTick(); await new Promise(setImmediate);
  assert.equal(btn.hidden,false);
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateReady,"queued");
  await btn.click();
  assert.equal(sent.length,1,"automatic restart status remains passive while idle");
  csrf="";config={build:"new"};
  now+=5000; idleTick(); await new Promise(setImmediate);
  assert.equal(paths.at(-1),"/api/config");
  assert.deepEqual(builds,["new"]);
  document.hidden=true;
  const before=paths.length;
  now+=5000; idleTick(); await new Promise(setImmediate);
  assert.equal(paths.length,before);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("PAYLOAD", json.dumps(payload)).replace("BLOCK", block)
    subprocess.run(["node", "-e", harness], check=True, timeout=10)
