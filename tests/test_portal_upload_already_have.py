"""Browser half of 'already have it' (#1244): probe by content key before sending bytes."""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal_page_js

SOURCE = portal_page_js.JS


def _js() -> str:
    start = SOURCE.index("const SC_PROBE_BUDGET_MS=")
    return SOURCE[start:SOURCE.index("// #4000 ruling 3:", start)]


HARNESS = r"""
const KEY="qh:"+"a".repeat(32);
let csrf="tok",cancelUpload=false,queueRevision=3,queueCommandSeq=0,clientHeaders={},texts={},hashCalls=0,keyResult=KEY;
const monitorText=(id,v)=>{if(texts[id]!==v)texts[id]=v};
const scQuickKey=async()=>{hashCalls++;return keyResult};
let fetches=[],reply=null,actions=[],actionFails=false,batchCastTarget="";
function fetch(url,opts){
  fetches.push({url,opts});
  if(reply instanceof Error)return Promise.reject(reply);
  if(reply==="hang")return new Promise((_,rej)=>opts.signal.addEventListener("abort",()=>rej(Error("aborted"))));
  return Promise.resolve({ok:reply.status===undefined||reply.status<400,json:async()=>reply.body});
}
async function post(path,body){actions.push({path,body});if(actionFails)throw Error("nope");return{ok:true,message:"Added to the queue."}}
const file={size:5000,name:"a.mkv"};
async function probe(r){reply=r;fetches=[];return probeAlreadyHave(file,"tok")}
const eq=(a,b,m)=>{if(JSON.stringify(a)!==JSON.stringify(b))throw Error(m+": "+JSON.stringify(a))};
(async()=>{
  for(const tier of ["library","cache","mesh"])
    eq(await probe({body:{ok:true,status:"have",tier,key:KEY}}),{tier,key:KEY},"hit "+tier);
  const sent=JSON.parse(fetches[0].opts.body);
  eq(sent,{key:KEY,size:5000},"probe body");
  if(fetches[0].url!=="/api/uploads/probe"||fetches[0].opts.headers["X-CSRF-Token"]!=="tok")throw Error("probe request shape");
  // Everything else must fall back to a normal upload (null), silently.
  eq(await probe({body:{ok:true,status:"upload"}}),null,"miss");
  eq(await probe({body:{ok:true,status:"seen",tier:"receipt"}}),null,"seen never skips");
  eq(await probe({body:{ok:true,status:"have",tier:"upload",upload_id:"x"}}),null,"own upload uses the normal reuse path");
  eq(await probe({body:{ok:true,status:"have",tier:"library",key:"qh:"+"b".repeat(32)}}),null,"forged key");
  eq(await probe({body:{ok:true,status:"have",tier:"library"}}),null,"missing key");
  eq(await probe({body:{ok:true,status:"have",tier:"bogus",key:KEY}}),null,"unknown tier");
  eq(await probe({status:500,body:{ok:false,error:"x"}}),null,"server error");
  eq(await probe({status:403,body:null}),null,"null body");
  eq(await probe(Error("offline")),null,"network error");
  const t0=Date.now();eq(await probe("hang"),null,"timeout");
  if(Date.now()-t0<1400||Date.now()-t0>3000)throw Error("client budget not ~1.5s: "+(Date.now()-t0));
  // No key (hash failed/timeout), empty file, stale session or cancelled: no request at all.
  keyResult=null;fetches=[];reply={body:{}};eq(await probeAlreadyHave(file,"tok"),null,"no key");
  if(fetches.length)throw Error("probed without a key");
  keyResult=KEY;fetches=[];eq(await probeAlreadyHave({size:0},"tok"),null,"empty");
  eq(await probeAlreadyHave(file,"other"),null,"stale session");
  cancelUpload=true;eq(await probeAlreadyHave(file,"tok"),null,"cancelled");cancelUpload=false;
  if(fetches.length)throw Error("unexpected fetch");
  // Redeem: queue vs play, and failure falls back (false) rather than throwing.
  if(!await redeemAlreadyHave({tier:"library",key:KEY},true,"tok"))throw Error("queue redeem");
  if(actions[0].body.action!=="queue_add_key"||actions[0].body.key!==KEY)throw Error("queue action");
  // Play needs the confirmed cast target (#5510); without one it falls back to the upload.
  if(await redeemAlreadyHave({tier:"mesh",key:KEY},false,"tok")!==false)throw Error("play redeem without a cast target");
  if(actions.length!==1)throw Error("play without a target must not post");
  batchCastTarget="c".repeat(64);
  if(!await redeemAlreadyHave({tier:"mesh",key:KEY},false,"tok"))throw Error("play redeem");
  if(actions[1].body.action!=="play_key"||actions[1].body.cast_target!==batchCastTarget)throw Error("play action");
  actionFails=true;
  if(await redeemAlreadyHave({tier:"mesh",key:KEY},true,"tok")!==false)throw Error("failed redeem must fall back");
  actionFails=false;
  if(await redeemAlreadyHave({tier:"mesh",key:KEY},true,"changed")!==false)throw Error("stale session redeem");
  console.log("ok");
})().catch(e=>{console.error(e);process.exitCode=1});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_probe_hit_skips_miss_error_forgery_seen_fall_back():
    result = subprocess.run(["node", "-e", _js() + HARNESS], capture_output=True, text=True,
                            timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_upload_flow_probes_before_creating_the_upload_and_never_sends_bytes_on_a_hit():
    start = SOURCE.index("const {fingerprint,hit,duration}=await prepareUploadAdmission(")
    branch = SOURCE[start:SOURCE.index('if(typeof state.existing==="string"){', start)]
    harness = r"""
const assert=require("node:assert/strict"),events=[],retired=[],notes=[];
let session="token",csrf=session,cancelUpload=false,batchIndex=0,batchAdded=0,queueOnly=true,quickCastFlow=false,warmIdentity=null;
const batchFiles=[{name:"cached.mkv",size:5000},{name:"fresh.mkv",size:6000},
                  {name:"failed-redeem.mkv",size:7000}];
const batchCastTarget=null,json={};
let state;
let mp4Walk=null;const startMp4Boxes=()=>null;const mp4BoxesWithin=async()=>null;
async function prepareUploadAdmission(file){events.push(["probe",file.name]);return {fingerprint:"fp",duration:20,hit:file.name==="fresh.mkv"?null:{tier:"library",key:file.name}}}
async function redeemAlreadyHave(hit){events.push(["redeem",hit.key]);return hit.key==="cached.mkv"}
async function discardUpload(){throw Error("unexpected cancellation")}
async function uploadRequest(method,path,body){assert.equal(method,"POST");assert.equal(path,"/api/uploads");events.push(["create",JSON.parse(body).name]);return {}}
function monitorText(){} function fileUnits(n){return String(n)}
function transferEvent(){} function transferView(phase,received,size,note){assert.equal(phase,"deliver");assert.equal(received,size);notes.push(note)}
function retireLocalUpload(i){retired.push(i)}
function showError(){} async function refresh(){}
(async()=>{
while(batchIndex<batchFiles.length){
  const file=batchFiles[batchIndex];
""" + branch + r"""
  batchIndex++;
}
assert.deepEqual(events,[["probe","cached.mkv"],["redeem","cached.mkv"],
  ["probe","fresh.mkv"],["create","fresh.mkv"],
  ["probe","failed-redeem.mkv"],["redeem","failed-redeem.mkv"],["create","failed-redeem.mkv"]]);
assert.deepEqual(retired,[0]);assert.equal(batchAdded,1);
assert.match(notes[0],/Already on the house library.*added instantly/);
console.log("ok");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True,
                            timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_probe_status_writes_only_when_text_changes():
    monitor = SOURCE[SOURCE.index("function monitorText("):SOURCE.index("function transferEvent(")]
    harness = r"""
const assert=require("node:assert/strict");
let value="",writes=0,requests=0;
const node={get textContent(){return value},set textContent(v){value=v;writes++}};
const $=id=>id==="transferOperation"?node:null;
let csrf="tok",cancelUpload=false,clientHeaders={};
const scQuickKey=async(file,opts)=>{opts.onProgress(1,2);opts.onProgress(1,2);return "qh:"+"a".repeat(32)};
async function fetch(){requests++;return {ok:true,json:async()=>({status:"upload"})}}
"""
    scenario = r"""
(async()=>{
  assert.equal(await probeAlreadyHave({size:5},"tok"),null);
  assert.equal(await probeAlreadyHave({size:5},"tok"),null);
  assert.equal(writes,1);assert.equal(requests,2);
  assert.match(value,/50%/);
  console.log("ok");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness + monitor + _js() + scenario],
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_mp4_walk_starts_before_admission_and_wait_stays_bounded():
    """#7953: the optional box walk overlaps fingerprint/probe; only a 300ms cap follows."""
    start = SOURCE.index("const mp4Walk=queueOnly?null:startMp4Boxes(file);")
    assert start < SOURCE.index("await prepareUploadAdmission(", start)
    assert SOURCE.index("await prepareUploadAdmission(", start) < SOURCE.index("await mp4BoxesWithin(mp4Walk,300)")
    begin = SOURCE.index("function startMp4Boxes(")
    helpers = SOURCE[begin:SOURCE.index("async function prepareUploadAdmission(", begin)]
    harness = r"""
const assert=require("node:assert/strict");
let rejects=false,never=false;
const walkMp4Boxes=()=>never?new Promise(()=>{}):rejects?Promise.reject(Error("x")):Promise.resolve([["ftyp",0,8]]);
""" + helpers + r"""
(async()=>{
assert.deepEqual(await mp4BoxesWithin(startMp4Boxes({}),300),[["ftyp",0,8]]);
rejects=true;assert.equal(await mp4BoxesWithin(startMp4Boxes({}),300),null);
never=true;const t=Date.now();
assert.equal(await mp4BoxesWithin(startMp4Boxes({}),30),null);
assert.ok(Date.now()-t<1000);
console.log("ok");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True,
                            timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
