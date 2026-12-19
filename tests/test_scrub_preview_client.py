"""Browser scrub-preview client (#2071): stale, oversize and unavailable frames
are never painted, one request is in flight, and the body carries no paths.

The page's own preview functions run under node with a fake DOM, fetch and
timers; no browser, receiver or FFmpeg is involved.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal

HARNESS = r"""
const assert=require("node:assert/strict");
const timers=[];
const setTimeout=(fn,ms)=>{if(ms<1000)timers.push(fn);return timers.length}; // 5 s deadline never fires
const clearTimeout=()=>{};
const performance={now:()=>1e6};
const clock=x=>String(x);
const status={text:""};
const monitorText=(id,t)=>{status.text=t};
const draws=[];
const ctx={clearRect(){},drawImage(){draws.push(1)}};
const els={
  scrubPreview:{open:true,hidden:false},
  scrubFrame:{hidden:true,width:0,height:0,getContext:()=>ctx,setAttribute(){}},
  dashboard:{dataset:{}},
};
const $=id=>els[id];
let csrf="tok",stalePage=false;
const document={hidden:false};
const clientHeaders={};
const sent=[];
let pending=[];
const fetch=(url,opts)=>new Promise(res=>{sent.push(JSON.parse(opts.body));pending.push(res)});
const reply=(size,stamp,type="image/jpeg",status=200)=>({status,ok:status<300,
  headers:{get:k=>k==="Content-Type"?type:(k==="X-Preview-Position"?stamp:null)},
  blob:async()=>({size})});
const createImageBitmap=async()=>({width:640,height:360,close(){}});
const tick=()=>new Promise(r=>setImmediate(r));
async function settle(){for(let i=0;i<6;i++)await tick()}
async function fire(){while(timers.length)timers.shift()();await settle()}
SEGMENT
"""


def _segment() -> str:
    html = portal._HTML
    start = html.index("let previewToken=null")
    end = html.index('previewPanel.addEventListener("toggle"', start)
    return html[start:end]


def _run(body: str) -> None:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = HARNESS.replace("SEGMENT", _segment()) + "\n(async()=>{\n" + body + "\n})().catch(e=>{console.error(e);process.exit(1)});"
    result = subprocess.run(["node", "-e", script], check=False, capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_good_frame_is_drawn_and_body_has_no_path_or_index():
    _run("""
syncScrubPreview({can_preview:true,preview_id:"p".repeat(32),position:5});
await fire();
assert.equal(sent.length,1);
assert.deepEqual(Object.keys(sent[0]).sort(),["exact","position","preview_id"]);
pending.shift()(reply(1000,"5"));await settle();
assert.equal(draws.length,1);assert.equal(status.text,"Frame at 5");
""")


def test_oversize_far_stamp_and_wrong_type_are_never_painted():
    _run("""
syncScrubPreview({can_preview:true,preview_id:"p".repeat(32),position:5});
for(const r of [reply(262145,"5"),reply(1000,"60"),reply(1000,null),reply(1000,"5","text/html"),reply(0,"5","image/jpeg",409)]){
  scrubAt(5);await fire();
  pending.shift()(r);await settle();
}
assert.equal(draws.length,0);
assert.equal(els.scrubFrame.hidden,true);
""")


def test_source_change_mid_flight_discards_the_late_frame():
    _run("""
syncScrubPreview({can_preview:true,preview_id:"a".repeat(32),position:5});
await fire();
syncScrubPreview({can_preview:true,preview_id:"b".repeat(32)});
pending.shift()(reply(1000,"5"));await settle();
assert.equal(draws.length,0);
syncScrubPreview({can_preview:false});
await fire();
assert.equal(sent.length,1);
""")


def test_dragging_keeps_one_request_in_flight_and_latest_position_wins():
    _run("""
syncScrubPreview({can_preview:true,preview_id:"p".repeat(32),position:1});
await fire();
assert.equal(sent.length,1);
for(const p of [10,20,30])scrubAt(p);
await fire();
assert.equal(sent.length,1);
pending.shift()(reply(1000,"1"));await settle();
await fire();
assert.equal(sent.length,2);
assert.equal(sent[1].position,30);
""")


def test_hidden_panel_or_page_makes_no_request():
    _run("""
syncScrubPreview({can_preview:true,preview_id:"p".repeat(32),position:1});
await fire();pending.shift()(reply(1000,"1"));await settle();
const before=sent.length;
els.scrubPreview.open=false;scrubAt(9);await fire();
els.scrubPreview.open=true;document.hidden=true;scrubAt(9);await fire();
document.hidden=false;stalePage=true;scrubAt(9);await fire();
assert.equal(sent.length,before);
""")


def test_cached_frame_paint_latency_p95_is_under_bound():
    """Server-cached frames are fake instant replies; the client's own
    reply-to-paint path must stay far below the 100 ms LAN target (#2071)."""
    _run("""
syncScrubPreview({can_preview:true,preview_id:"p".repeat(32),position:1});
await fire();
const lat=[];
for(let i=0;i<60;i++){
  const t0=process.hrtime.bigint();
  const before=draws.length;
  pending.shift()(reply(2000,String(1+i)));
  for(let k=0;k<50&&draws.length===before;k++)await tick();
  assert.ok(draws.length>before,"no paint at "+i+" sent="+sent.length+" pending="+pending.length);
  lat.push(Number(process.hrtime.bigint()-t0)/1e6);
  scrubAt(2+i);await fire();
}
assert.equal(lat.length,60);
lat.sort((a,b)=>a-b);
const p95=lat[Math.ceil(lat.length*0.95)-1];
assert.ok(p95<100,"cached scrub paint p95 "+p95+" ms");
""")
