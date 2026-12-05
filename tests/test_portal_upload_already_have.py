"""Browser half of 'already have it' (#1244): probe by content key before sending bytes."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest

SOURCE = (Path(__file__).resolve().parents[1] / "src" / "portal_page_js.py").read_text("utf-8")


def _js() -> str:
    start = SOURCE.index("const SC_PROBE_BUDGET_MS=")
    return SOURCE[start:SOURCE.index("const UPLOAD_FINGERPRINT_BYTES=", start)]


HARNESS = r"""
const KEY="qh:"+"a".repeat(32);
let csrf="tok",cancelUpload=false,queueRevision=3,queueCommandSeq=0,clientHeaders={},texts={},hashCalls=0,keyResult=KEY;
const monitorText=(id,v)=>{if(texts[id]!==v)texts[id]=v};
const scQuickKey=async()=>{hashCalls++;return keyResult};
let fetches=[],reply=null,actions=[],actionFails=false;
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
  if(!await redeemAlreadyHave({tier:"mesh",key:KEY},false,"tok"))throw Error("play redeem");
  if(actions[1].body.action!=="play_key")throw Error("play action");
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


def test_upload_flow_probes_before_creating_the_upload_and_never_sends_bytes_on_a_hit():
    handler = SOURCE.split('$("uploadButton").addEventListener("click"', 1)[1]
    probe = handler.index("await probeAlreadyHave(file,session)")
    redeem = handler.index("await redeemAlreadyHave(hit,queueOnly,session)")
    create = handler.index('uploadRequest("POST","/api/uploads",JSON.stringify({name:file.name')
    assert probe < redeem < create
    hit_block = handler[redeem:create]
    assert "Already on the house library — " in hit_block and "added instantly" in hit_block
    assert "continue;" in hit_block and "sendChunk" not in hit_block
    assert "batchIndex++" in hit_block and "retireLocalUpload(batchIndex)" in hit_block


def test_no_new_markup_or_css_and_status_writes_only_on_change():
    js = _js()
    assert "createElement" not in js and "innerHTML" not in js and "MutationObserver" not in js
    assert "textContent=" not in js          # all writes go through monitorText (compares first)
    css = (Path(__file__).resolve().parents[1] / "src" / "portal_page_css.py").read_text("utf-8")
    assert "uploads/probe" not in css and "already-have" not in css
