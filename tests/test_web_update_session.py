"""Fence header update effects to the room session that initiated them."""
import shutil
import subprocess

import pytest

import portal_page_update_js


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_delayed_update_header_effects_are_session_local():
    """Exercise the actual shipped IIFE, including delayed GET/POST bodies."""
    js = portal_page_update_js.JS
    block = js[:js.index("\n})();") + len("\n})();")]
    harness = r"""
const assert=require("node:assert/strict");
const btn={hidden:true,disabled:true,dataset:{},addEventListener(_event,fn){this.click=fn},
  setAttribute(){},removeAttribute(){}};
const line={hidden:true,dataset:{}};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:line,addEventListener(){}};
const window={addEventListener(){}},clientHeaders={};
let csrf="room-a",stalePage=false,now=100000,reads=0,identity=[],rollovers=0,errors=[],sent=[],confirmations=0;
Date.now=()=>now;
const reloadForChangedBuild=d=>{identity.push(d?.build);return false};
const scReloadWhenBack=()=>{rollovers++};
const confirm=()=>{confirmations++;return true};
const showError=(_where,message)=>errors.push(message);
const setInterval=()=>1,clearInterval=()=>{};
const current={ok:true,state:"current",can_start:true,build:"current",
  home:{state:"current",action:"check",headline:"Up to date",tone:"ok"}};
const ready={ok:true,state:"available",can_start:true,build:"current",
  home:{state:"available",headline:"Update ready",restarts:true}};
let payload=current,getPending=null,postPending=null;
const fetch=async()=>{reads++;const wait=getPending;getPending=null;
  return {ok:true,json:()=>wait?wait.promise:Promise.resolve(payload)}};
const post=async(path,body)=>{sent.push([path,body]);const wait=postPending;postPending=null;
  return wait?wait.promise:{ok:true,restarted:false}};
function deferred(){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});
  return {promise,resolve,reject}}
BLOCK
async function tick(){now+=5000;window.updateTick();await new Promise(setImmediate)}
(async()=>{
  await tick();
  assert.equal(btn.textContent,"Check for updates");
  // An old status body must not trigger even an identity check on a stale page.
  let pending=deferred();getPending=pending;await tick();
  const before=identity.length;stalePage=true;
  pending.resolve({...ready,state:"restarting",build:"old-reply"});
  await new Promise(setImmediate);
  assert.equal(identity.length,before);
  assert.equal(rollovers,0);
  stalePage=false;csrf="room-b";await tick();
  // A pending check from a previous room cannot show its error or retain its
  // optimistic acknowledgement after the next room has been joined.
  pending=deferred();postPending=pending;
  let click=btn.click();assert.equal(btn.textContent,"Checking updates…");
  csrf="room-c";await tick();
  pending.reject(Error("old session error"));await click;
  assert.equal(errors.length,0);
  assert.equal(btn.textContent,"Check for updates");
  assert.equal(btn.disabled,false);
  assert.equal(sent.length,1);
  // A successful old apply may ask for confirmation or claim a restart.
  payload=ready;await tick();
  pending=deferred();postPending=pending;click=btn.click();
  csrf="room-d";payload=current;await tick();
  pending.resolve({ok:true,needs_confirmation:true,restarted:true,message:"old"});
  await click;
  assert.equal(confirmations,0);
  assert.equal(rollovers,0);
  assert.equal(sent.length,2);
  assert.equal(btn.textContent,"Check for updates");
  // Logout during an outstanding request must not schedule a replacement POST
  // or an old-session error/status refresh.
  pending=deferred();postPending=pending;click=btn.click();
  csrf="";const readsBeforeLogout=reads;
  pending.reject(Error("logged out"));await click;
  assert.equal(reads,readsBeforeLogout);
  assert.equal(errors.length,0);
  assert.equal(sent.length,3);
  csrf="room-e";await tick();
  // Current-session failures still report and reconcile; no command replay.
  pending=deferred();postPending=pending;click=btn.click();
  pending.reject(Error("current failure"));await click;
  assert.deepEqual(errors,["current failure"]);
  assert.equal(btn.disabled,false);
  assert.equal(sent.length,4);
  assert.equal(rollovers,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("BLOCK", block)
    subprocess.run(["node", "-e", harness], check=True, timeout=10)
