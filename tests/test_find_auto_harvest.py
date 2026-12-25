"""One submission keeps harvesting by itself, bounded and cancellable (Refs #9183 #9521)."""
import shutil
import subprocess

import pytest

import portal_page_js


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_further_passes_are_automatic_bounded_and_cancelled_by_a_new_search():
    js = portal_page_js.JS
    start = js.index("  const harvestPassLimit=")
    helper = js[start:js.index("  const magnetResultLimit=", start)]
    harness = r"""
const assert=require("node:assert/strict");
let generation=1,csrf="s",busy=false,pending=null,drains=0;
const timers=[],setTimeout=fn=>timers.push(fn),drain=async()=>{drains++};
""" + helper + r"""
const job={q:"open film",session:"s",generation:1};
const run=()=>{const fn=timers.shift();if(fn)fn()};
harvestOn(job,{});run();                       // the first answer always asks once more
assert.equal(pending.pass,1);assert.equal(drains,1);
const more={harvest:{more:true,progress:true}};
pending=null;harvestOn({...job,pass:1},more);run();assert.equal(pending.pass,2);
for(const harvest of [{more:false,progress:true},{more:true,progress:false}])harvestOn({...job,pass:2},{harvest});
harvestOn({...job,pass:harvestPassLimit},more);
assert.equal(timers.length,0);                 // exhausted, cooling down or at the limit
pending=null;harvestOn(job,{});generation=2;run();assert.equal(pending,null);  // a new search wins
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_only_a_further_pass_sends_the_server_continuation_flag():
    js = portal_page_js.JS
    start = js.index("async function postMagnetStream(")
    helper = js[start:js.index("const keepScreenOn=", start)]
    harness = r"""
const assert=require("node:assert/strict");
const stalePage=false,csrf="fixture",clientHeaders={},bodies=[];
const payload=new TextEncoder().encode('event: final\ndata: {"results":[]}\n\nevent: done\ndata: {}\n\n');
const fetch=async(url,options)=>{bodies.push(JSON.parse(options.body));
  return {ok:true,body:{getReader:()=>({read:async()=>({value:payload,done:true})})}}};
""" + helper + r"""
(async()=>{
  await postMagnetStream({q:"open film"},undefined,()=>{},false);
  await postMagnetStream({q:"open film"},undefined,()=>{},true);
  assert.deepEqual(bodies,[{q:"open film"},{q:"open film",more:true}]);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
