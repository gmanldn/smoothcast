"""Web home update control contract: no browser or real receiver required."""
import json
import shutil
import subprocess

import pytest

import portal_page_js
import update_js_slice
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
    block = update_js_slice.with_rollover(js, js[start:js.index("\n})();", start) + len("\n})();")])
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
let postError=null;
const post=async(path,body)=>{sent.push([path,body]);if(postError)throw Error(postError);return {ok:true}};
let ticks=[];
const setInterval=(fn,ms)=>{ticks.push([fn,ms]);return ticks.length},clearInterval=()=>{};
const showError=()=>{};
let now=100000;
Date.now=()=>now;
BLOCK
(async()=>{
  window.updateTick(); await new Promise(setImmediate);
  assert.equal(btn.hidden,false);
  assert.equal(btn.textContent,"Up to date");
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
  // #1976: a determined no-restart scope is applied silently, so even a guest is
  // not asked to open the browser on the SmoothCast computer.
  payload={ok:true,state:"available",can_start:false,home:{headline:"Update ready",restarts:false,action:null}};
  now+=5001; healthyTick(); await new Promise(setImmediate);
  assert.equal(btn.hidden,false);
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateAction,undefined);
  assert.doesNotMatch(btn.title,/SmoothCast computer/);
  assert.doesNotMatch(attributes["aria-label"]??"",/SmoothCast computer/);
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
  assert.equal(btn.disabled,false);
  assert.equal(btn.dataset.updateReady,"queued");
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.dataset.statusTone,"warn");
  assert.equal(line.hidden,true);
  assert.match(btn.title,/v2.6.527/);
  assert.equal(sent.length,1); // status polling never requests a restart
  await btn.click();
  assert.deepEqual(sent.at(-1),["/api/update",{action:"check"}]);
  assert.equal(btn.textContent,"Checking updates…");
  assert.equal(btn.disabled,true,"successful check retains bounded acknowledgement");
  payload={...payload,casting:false};
  now+=5000; idleTick(); await new Promise(setImmediate);
  assert.equal(btn.hidden,false);
  assert.equal(btn.textContent,"Update ready");
  assert.equal(btn.disabled,false);
  assert.equal(btn.dataset.updateReady,"queued");
  postError="Update response timed out";
  await btn.click();
  assert.equal(sent.length,3,"timeout must never replay a POST");
  assert.equal(btn.disabled,false,"fresh authoritative state restores safe recheck");
  assert.equal(btn.textContent,"Update ready","failed POST must not retain optimistic acknowledgement");
  assert.equal(btn.dataset.updateAction,"check");
  postError=null;
  payload={...payload,can_start:false};
  now+=5000; idleTick(); await new Promise(setImmediate);
  assert.equal(btn.disabled,true,"guest cannot recheck an armed update");
  await btn.click();
  assert.equal(sent.length,3);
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


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_update_post_has_bounded_response_and_never_replays():
    js = portal_page_js.JS
    start = js.index("async function post(path,body){")
    block = js[start:js.index("\nconst keepScreenOn=", start)]
    harness = r"""
const assert=require("node:assert/strict");
let stalePage=false,csrf="paired",clientHeaders={},calls=0,delay=null,cleared=false,expire;
const setTimeout=(fn,ms)=>{expire=fn;delay=ms;return 1};
const clearTimeout=()=>{cleared=true};
const fetch=(_path,options)=>{calls++;return new Promise((_resolve,reject)=>{
  assert.ok(options.signal,"update commands require cancellation");
  options.signal.addEventListener("abort",()=>reject(Error("aborted")));
})};
BLOCK
(async()=>{
  const pending=post("/api/update",{action:"check"});
  assert.equal(delay,20000);
  expire();
  await assert.rejects(pending,/Update response timed out.*may have succeeded/);
  assert.equal(calls,1);
  assert.equal(cleared,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("BLOCK", block)
    subprocess.run(["node", "-e", harness], check=True, timeout=10)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_service_pending_update_rechecks_without_apply_or_reload():
    """Exercise the served update IIFE, not a duplicate button state machine."""
    js = portal_page_js.JS
    start = js.index('(function(){\n  const btn=document.getElementById("updateBtn")')
    block = update_js_slice.with_rollover(js, js[start:js.index("\n})();", start) + len("\n})();")])
    harness = r"""
const assert=require("node:assert/strict");
const btn={hidden:true,disabled:false,dataset:{},addEventListener(_event,fn){this.click=fn},
  setAttribute(){},removeAttribute(){}};
const line={hidden:true,dataset:{}};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:line,addEventListener(){}};
const window={addEventListener(){}},clientHeaders={};
let csrf="paired",stalePage=false,now=100000,identityChecks=0,rollovers=0,reads=0;
Date.now=()=>now;
const reloadForChangedBuild=()=>{identityChecks++;return false};
const scReloadWhenBack=()=>{rollovers++};
let payload={ok:true,state:"deferred",can_start:true,needs_restart:false,auto_restart:true,
  bounce_blocked:"settlement_pending",message:"Awaiting local settlement",home:{headline:"Update prepared"}};
const fetch=async()=>{reads++;return {ok:true,json:async()=>payload}};
const sent=[];
const post=async(path,body)=>{sent.push([path,body]);return {ok:true,restarted:false}};
const setInterval=()=>1,clearInterval=()=>{},showError=()=>{};
BLOCK
async function tick(){now+=5000;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  await tick();
  assert.equal(btn.textContent,"Update pending");
  assert.equal(btn.dataset.updateAction,"check");
  assert.equal(btn.disabled,false);
  assert.match(btn.title,/Awaiting local settlement/);
  assert.equal(btn.dataset.statusDetail,"Finishing update");
  assert.equal(sent.length,0);
  await btn.click();
  assert.deepEqual(sent,[["/api/update",{action:"check"}]]);
  assert.equal(btn.textContent,"Checking updates…");
  assert.equal(btn.disabled,true);
  await btn.click();
  assert.equal(sent.length,1);
  payload={...payload,needs_restart:true,bounce_blocked:"restart_unproven",
    message:"Waiting for proof that a restart is safe"};
  await tick();
  assert.equal(btn.textContent,"Verifying update");
  assert.equal(btn.dataset.updateAction,"check");
  assert.equal(btn.disabled,false);
  assert.match(btn.title,/Waiting for proof/);
  assert.equal(btn.dataset.statusDetail,"Checking update");
  for(const [reason,casting,expected] of [
    ["uptime",false,"Installs in a moment"],["claim_refused",false,"Waiting to restart"],
    ["",true,"Waiting for room"],["constructor",false,"2.7.191"]]){
    payload={...payload,bounce_blocked:reason,casting,target_version:"2.7.191"};
    await tick();assert.equal(btn.dataset.statusDetail,expected);
    assert.equal(btn.dataset.updateAction,"check");
    assert.match(btn.title,/2.7.191/);
  }
  payload={...payload,bounce_blocked:"restart_unproven",casting:false};
  payload={...payload,can_start:false};
  await tick();
  assert.equal(btn.textContent,"Verifying update");
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateAction,undefined);
  await btn.click();
  assert.equal(sent.length,1);
  payload={...payload,can_start:true,needs_restart:false,bounce_blocked:"settlement_pending"};
  await tick();
  assert.equal(btn.textContent,"Update pending");
  payload={ok:true,state:"current",can_start:true,home:{state:"current",action:"check",headline:"Up to date",tone:"ok"}};
  await tick();
  assert.equal(btn.dataset.statusDetail,undefined);
  assert.equal(btn.dataset.updateReady,undefined);
  assert.equal(sent.length,1);
  assert.ok(reads>=5);
  assert.equal(identityChecks,reads); // observe actual build identity
  assert.equal(rollovers,0); // no restart or page rollover requested
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("BLOCK", block)
    subprocess.run(["node", "-e", harness], check=True, timeout=10)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
@pytest.mark.parametrize("state", ["available", "deferred"])
def test_retained_candidate_header_is_check_only(state):
    js = portal_page_js.JS
    start = js.index('(function(){\n  const btn=document.getElementById("updateBtn")')
    block = update_js_slice.with_rollover(js, js[start:js.index("\n})();", start) + len("\n})();")])
    stale = {"state": state, "discovery_failed": True, "can_update": False,
             "auto_restart": True, "needs_restart": True, "casting": True,
             "target_version": "2.8.0", "message": "Update retained."}
    host = {**stale, "ok": True, "can_start": True,
            "home": portal_update_status.home_status(stale, can_start=True)}
    guest = {**host, "can_start": False,
             "home": portal_update_status.home_status(stale, can_start=False)}
    harness = r"""
const assert=require("node:assert/strict");
const btn={hidden:true,disabled:false,dataset:{},addEventListener(_e,fn){this.click=fn},
  setAttribute(){},removeAttribute(){}};
const line={hidden:true,dataset:{}};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:line,addEventListener(){}};
const window={addEventListener(){}},clientHeaders={};
let csrf="paired",stalePage=false,now=100000,payload=HOST,sent=[];
Date.now=()=>now;
const reloadForChangedBuild=()=>false,showError=()=>{};
const fetch=async()=>({ok:true,json:async()=>payload});
const post=async(_path,body)=>{sent.push(body);return {ok:true}};
const setInterval=()=>1,clearInterval=()=>{};
BLOCK
async function tick(){now+=60001;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  await tick();
  assert.equal(btn.textContent,"Check for updates");
  assert.equal(btn.dataset.updateAction,"check");
  assert.equal(btn.dataset.updateReady,undefined);
  assert.equal(btn.dataset.statusDetail,"Check again");
  assert.doesNotMatch(btn.title,/restart|reboot|to install/i);
  await btn.click();
  assert.deepEqual(sent,[{action:"check"}]);
  payload=GUEST;await tick();
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateAction,undefined);
  assert.equal(btn.dataset.updateReady,undefined);
  assert.doesNotMatch(btn.title,/restart|reboot|to install/i);
  await btn.click();
  assert.equal(sent.length,1);
  payload={...HOST,rechecking:true,home:{headline:"Checking for updates",detail:"Checking the retained candidate.",action:null,busy:true}};
  await tick();
  assert.equal(btn.textContent,"Checking updates…");
  assert.equal(btn.disabled,true);
  assert.equal(btn.dataset.updateAction,undefined);
  assert.equal(btn.dataset.updateReady,undefined);
  await btn.click();
  assert.equal(sent.length,1);
  payload={ok:true,state:"available",can_start:true,can_update:true,
    home:{state:"available",headline:"Update ready",restarts:true,action:"update"}};
  await tick();
  assert.equal(btn.textContent,"Update and restart page");
  assert.equal(btn.dataset.updateReady,"ready");
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("HOST", json.dumps(host)).replace("GUEST", json.dumps(guest)).replace("BLOCK", block)
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
